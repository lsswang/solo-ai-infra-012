"""Calibration engine: grade readings and issue de-duplicated rechecks.

Key behaviours:

* **Version pinning.** Each reading is graded under the reference version in
  force *when it was received* (logical clock).  A re-signing therefore only
  affects readings received after it.  The recheck receipt records the version,
  machine, reference fingerprint and the exact record count used —— so it is
  retrievable later "by its old version" even after re-signing.
* **Late results cannot alter the current round.** A result for a non-active
  version is filed under its own round but never mutates current desk state.
* **One receipt per record.** A receipt is content-addressed over
  (machine, version, problem, reading_id, canonical value, unit, count).  The
  same record replayed -> same receipt (dedup); two distinct records at
  identical values -> two receipts (逐条 counting preserved).
* **Order invariance.** Consultation depends only on the sorted reference set
  and the reading.
* **Bounded memory.** Receipts are stored as compact tuples under a per-round
  header; full dicts are materialised only on lookup.  No per-reading audit is
  retained, so a full 96k-reading replay stays far under the RSS budget.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Dict, List, Optional, Tuple

from .canon import RefIndex, Risk
from . import policy
from .reference import ReferenceLibrary, ReferenceVersion, Uncalibrated


@dataclass(frozen=True, slots=True)
class ReadingResult:
    reading_id: str
    machine: str
    version: str
    unit_num: int
    unit_den: int
    n_records: int
    many: int
    below: int
    risk: Risk
    plateau: int
    canonical: str
    recheck: Optional[str]
    deduped: bool

    def as_dict(self) -> dict:
        return {
            "reading_id": self.reading_id,
            "machine": self.machine,
            "version": self.version,
            "unit": [self.unit_num, self.unit_den],
            "n_records": self.n_records,
            "many": self.many,
            "below": self.below,
            "risk": self.risk.as_dict(),
            "plateau": self.plateau,
            "canonical": self.canonical,
            "recheck": self.recheck,
            "deduped": self.deduped,
        }


@dataclass(slots=True)
class Round:
    """Desk state for one (machine, version) reference round.

    ``header`` holds fields shared by every receipt; ``receipts`` maps a
    receipt id to a compact tuple
    ``(reading_id, canonical, unit_num, unit_den, many, below,
       risk_level, risk_name, plateau)``.
    """

    machine: str
    version: str
    problem_id: str
    header: dict = field(default_factory=dict)
    receipts: Dict[str, tuple] = field(default_factory=dict)
    replays: Dict[str, int] = field(default_factory=dict)

    _TUPLE_FIELDS = (
        "reading_id", "canonical", "unit_num", "unit_den",
        "many", "below", "risk_level", "risk_name", "plateau",
    )

    def materialise(self, rid: str) -> dict:
        (reading_id, canonical, unit_num, unit_den, many, below,
         risk_level, risk_name, plateau) = self.receipts[rid]
        out = dict(self.header)
        out.update({
            "receipt_id": rid,
            "reading_id": reading_id,
            "canonical": canonical,
            "unit": [unit_num, unit_den],
            "many": many,
            "below": below,
            "risk": {"many": many, "score": risk_level,
                     "level": risk_level, "level_name": risk_name},
            "plateau": plateau,
        })
        return out


class CalibrationEngine:
    def __init__(self, library: ReferenceLibrary, problem_id: str = "default"):
        self.library = library
        self.problem_id = problem_id
        self.rounds: Dict[Tuple[str, str, str], Round] = {}
        self.results_by_round: Dict[Tuple[str, str, str], List[dict]] = {}
        self.clock = 0
        self._index_cache: Dict[Tuple[str, str], RefIndex] = {}
        self._fingerprint_cache: Dict[Tuple[str, str], str] = {}

    def _index(self, ref: ReferenceVersion) -> RefIndex:
        key = (ref.machine, ref.version)
        idx = self._index_cache.get(key)
        if idx is None:
            idx = RefIndex(ref.canon)
            self._index_cache[key] = idx
        return idx

    def _round(self, machine: str, ref: ReferenceVersion) -> Round:
        key = (machine, ref.version, self.problem_id)
        rnd = self.rounds.get(key)
        if rnd is None:
            fp = self._fingerprint_cache.get((machine, ref.version))
            if fp is None:
                fp = reference_fingerprint(ref)
                self._fingerprint_cache[(machine, ref.version)] = fp
            rnd = Round(machine, ref.version, self.problem_id)
            rnd.header = {
                "machine": machine,
                "reference_version": ref.version,
                "reference_fingerprint": fp,
                "n_records": ref.n_records,
                "problem_id": self.problem_id,
            }
            self.rounds[key] = rnd
        return rnd

    @staticmethod
    def _receipt_id(machine, version, problem, reading_id, canon_key, unit, many) -> str:
        payload = json.dumps(
            {"m": machine, "v": version, "p": problem, "r": reading_id,
             "c": canon_key, "u": list(unit), "n": many},
            sort_keys=True, separators=(",", ":"),
        ).encode()
        return "RC-" + hashlib.blake2b(payload, digest_size=16).hexdigest()

    def process_reading(
        self,
        machine: str,
        reading_id: str,
        value,
        unit: Tuple[int, int],
        *,
        clock: Optional[int] = None,
        version: Optional[str] = None,
    ) -> ReadingResult:
        if clock is None:
            self.clock += 1
            clock = self.clock
        else:
            self.clock = max(self.clock, clock)

        if machine not in self.library.active:
            raise Uncalibrated(machine)

        if version is None:
            ref = self.library.version_for_time(machine, clock)
        else:
            ref = self.library.get(machine, version)

        unit_scale = Fraction(unit[0], unit[1])
        canon, many, below, risk, plateau = self._index(ref).consult(value, unit_scale)
        canon_text = canon.text()

        recheck: Optional[str] = None
        deduped = False
        if many <= policy.RECHECK_MAX:
            rnd = self._round(machine, ref)
            rid = self._receipt_id(
                machine, ref.version, self.problem_id,
                reading_id, canon_text, unit, many
            )
            if rid in rnd.receipts:
                rnd.replays[rid] = rnd.replays.get(rid, 1) + 1
                deduped = True
            else:
                rnd.receipts[rid] = (
                    reading_id, canon_text, unit[0], unit[1],
                    many, below, risk.level, risk.level_name, plateau,
                )
            recheck = rid

        return ReadingResult(
            reading_id=reading_id, machine=machine, version=ref.version,
            unit_num=unit[0], unit_den=unit[1], n_records=ref.n_records,
            many=many, below=below, risk=risk, plateau=plateau,
            canonical=canon_text, recheck=recheck, deduped=deduped,
        )

    def record_result(self, receipt_id: str, result: dict, *, late: bool = False) -> bool:
        """Attach a lab result to a receipt, retrievable by its old version.

        Returns True when the result may act on the *current* desk state.  A
        result for a non-active version (a re-signed reference) is filed under
        its own round but returns False.
        """
        for (m, v, p), rnd in self.rounds.items():
            if receipt_id in rnd.receipts:
                owner_version = v
                break
        else:
            raise KeyError(f"unknown receipt {receipt_id}")

        is_current = self.library.active.get(m) == owner_version
        applies = bool(is_current and not late)
        self.results_by_round.setdefault((m, owner_version, p), []).append({
            "receipt_id": receipt_id,
            "result": result,
            "owner_version": owner_version,
            "applied_to_current": applies,
            "late": late,
        })
        return applies

    def lookup_receipt(self, receipt_id: str) -> Optional[dict]:
        for rnd in self.rounds.values():
            if receipt_id in rnd.receipts:
                return rnd.materialise(receipt_id)
        return None

    def receipt_count(self) -> int:
        return sum(len(r.receipts) for r in self.rounds.values())


def reference_fingerprint(ref: ReferenceVersion) -> str:
    payload = (
        f"{ref.machine}|{ref.version}|{ref.unit_num}/{ref.unit_den}|"
        f"{ref.n_records}|{ref.cosigned_at}"
    ).encode()
    return "FP-" + hashlib.blake2b(payload, digest_size=10).hexdigest()
