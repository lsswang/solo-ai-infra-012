"""Pipeline: load references, run groups, measure acceptance, replay.

Everything here is deterministic: no RNG is used after the synthetic group is
generated, so a replay of a group is byte-identical regardless of what else
was generated in between.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from fractions import Fraction
from typing import Dict, List, Optional, Tuple

from . import policy
from .engine import CalibrationEngine
from .reference import ReferenceLibrary, build_version, Uncalibrated
from .synth import Machine, build_group, Reading


# ---------------------------------------------------------------------------
# Library loading
# ---------------------------------------------------------------------------
def load_library(machines: List[Machine], version: str = "v1",
                 cosigned_at: int = 0) -> ReferenceLibrary:
    lib = ReferenceLibrary()
    for m in machines:
        if m.reference is None:
            lib.add_uncalibrated(m.name)
        else:
            ref = build_version(m.name, version, m.ref_unit[0], m.ref_unit[1],
                                cosigned_at, m.reference)
            lib.add(ref)
    return lib


# ---------------------------------------------------------------------------
# Streaming run: bounded memory (used for replay)
# ---------------------------------------------------------------------------
def _is_extreme_far(m: Machine, rd: Reading, ref_max_canon: Fraction) -> bool:
    """A planted extreme reading: far above the reference high end, both on
    the canonical axis."""
    canon = rd.value * Fraction(*m.read_unit)
    return canon > ref_max_canon + 10


@dataclass
class StreamSummary:
    kind: str
    seed: int
    fingerprint: str
    order_digest: str
    elapsed_s: float
    n_readings: int
    n_rechecks: int
    n_receipts: int
    n_extreme: int
    n_extreme_alarmed: int
    plateau_consistent: bool
    n_uncalibrated: int
    all_have_provenance: bool


class _Digest:
    """Incremental stable digest over per-reading decisions."""

    __slots__ = ("h",)

    def __init__(self):
        self.h = hashlib.blake2b(digest_size=20)

    def add(self, *parts) -> None:
        self.h.update(
            json.dumps(parts, separators=(",", ":")).encode()
        )

    def hex(self) -> str:
        return self.h.hexdigest()


def run_group_streaming(kind: str, seed: int,
                        ref_seed: Optional[int] = None) -> StreamSummary:
    """Grade a whole group while retaining only digests and counters."""
    t0 = time.perf_counter()
    machines, uncal = build_group(kind, seed, ref_seed=ref_seed)
    lib = load_library(machines, version="v1")
    eng = CalibrationEngine(lib, problem_id=f"{kind}")

    ref_max = {}
    for m in machines:
        if m.reference is not None:
            ref_max[m.name] = max(v * Fraction(*m.ref_unit) for v in m.reference)

    dec = _Digest()        # full decision fingerprint
    ord_dig = _Digest()    # risk-order fingerprint (machine, id, many)
    canon_map: Dict[Tuple[str, str], set] = {}
    n = n_recheck = n_extreme = n_extreme_alarmed = 0
    n_uncal = 0
    provenance_ok = True

    for m in machines:
        if m.reference is None:
            for rd in m.readings:
                try:
                    eng.process_reading(m.name, rd.reading_id, rd.value, m.read_unit)
                except Uncalibrated:
                    n_uncal += 1
            continue
        for rd in m.readings:
            r = eng.process_reading(m.name, rd.reading_id, rd.value, m.read_unit)
            n += 1
            if r.recheck:
                n_recheck += 1
            if not (r.machine and r.version and r.n_records == policy.REFERENCE_SIZE):
                provenance_ok = False
            dec.add(r.reading_id, r.machine, r.version, r.n_records,
                    r.many, r.below, r.risk.level, r.plateau, r.recheck)
            ord_dig.add(r.machine, r.reading_id, r.many)
            k = (r.machine, r.canonical)
            canon_map.setdefault(k, set()).add((r.many, bool(r.recheck)))
            if _is_extreme_far(m, rd, ref_max[m.name]):
                n_extreme += 1
                if r.many <= policy.RECHECK_MAX:
                    n_extreme_alarmed += 1

    elapsed = time.perf_counter() - t0
    return StreamSummary(
        kind=kind, seed=seed,
        fingerprint=dec.hex(), order_digest=ord_dig.hex(),
        elapsed_s=elapsed, n_readings=n, n_rechecks=n_recheck,
        n_receipts=eng.receipt_count(),
        n_extreme=n_extreme, n_extreme_alarmed=n_extreme_alarmed,
        plateau_consistent=all(len(v) == 1 for v in canon_map.values()),
        n_uncalibrated=n_uncal, all_have_provenance=provenance_ok,
    )


# ---------------------------------------------------------------------------
# Replay: three full runs, exact alignment
# ---------------------------------------------------------------------------
def replay_group(kind: str, seed: int, times: int = 3,
                ref_seed: Optional[int] = None) -> Dict[str, object]:
    """Run the group ``times`` times without retaining per-reading results.

    The reference is rebuilt identically each time (fixed), so risks and
    receipts must align exactly.  Each run is *streamed*: only an incremental
    digest and counters are kept, so peak memory stays bounded regardless of
    ``times``.
    """
    fps: List[str] = []
    orders_digest: List[str] = []
    elapsed: List[float] = []
    n_readings = n_rechecks = n_receipts = 0
    for _ in range(times):
        out = run_group_streaming(kind, seed, ref_seed=ref_seed)
        fps.append(out.fingerprint)
        orders_digest.append(out.order_digest)
        elapsed.append(out.elapsed_s)
        n_readings = out.n_readings
        n_rechecks = out.n_rechecks
        n_receipts = out.n_receipts
    aligned = all(f == fps[0] for f in fps) and all(
        o == orders_digest[0] for o in orders_digest
    )
    return {
        "kind": kind,
        "seed": seed,
        "times": times,
        "aligned": aligned,
        "fingerprint": fps[0],
        "elapsed_s": [round(e, 3) for e in elapsed],
        "max_elapsed_s": round(max(elapsed), 3),
        "total_elapsed_s": round(sum(elapsed), 3),
        "n_readings": n_readings,
        "n_rechecks": n_rechecks,
        "n_receipts": n_receipts,
    }


# ---------------------------------------------------------------------------
# Order-invariance check: shuffle record order, decisions must match by id
# ---------------------------------------------------------------------------
def order_invariance(kind: str, seed: int, ref_seed: Optional[int] = None) -> bool:
    machines_a, _ = build_group(kind, seed, ref_seed=ref_seed)
    machines_b = []
    for m in machines_a:
        shuffled = list(m.readings)
        # deterministic shuffle independent of PYTHONHASHSEED
        import random as _r
        _r.Random(seed * 13 + len(m.name)).shuffle(shuffled)
        machines_b.append(Machine(m.name, m.ref_unit, m.read_unit,
                                  m.reference, shuffled))

    def decide(machines):
        lib = load_library(machines)
        eng = CalibrationEngine(lib, problem_id=f"oi-{kind}")
        out = {}
        for m in machines:
            if m.reference is None:
                continue
            for rd in m.readings:
                res = eng.process_reading(m.name, rd.reading_id, rd.value, m.read_unit)
                out[rd.reading_id] = (res.many, res.risk.level, res.recheck)
        return out

    return decide(machines_a) == decide(machines_b)


# ---------------------------------------------------------------------------
# Re-signing scenario: version pinning, late results, first-usable delay
# ---------------------------------------------------------------------------
@dataclass
class ResignReport:
    machine: str
    first_usable_clock: int
    resign_clock: int
    pre_reads_version: Dict[str, str]
    post_reads_version: Dict[str, str]
    old_receipt_retrievable: bool
    old_receipt_missing_after: bool
    late_result_applied_to_current: bool
    new_round_receipts: int


def resign_scenario(seed: int = 7) -> ResignReport:
    """Simulate a machine whose reference is re-signed mid-stream.

    * reference v1 confirmed at clock 100 (first usable -> delay 100);
    * a genuine alarm reading arrives before re-sign -> v1 receipt;
    * v2 is re-signed at clock 500 (both versions kept, v2 active after);
    * the same physical reading class arriving after uses v2;
    * the v1 receipt stays retrievable by its old version after re-signing;
    * a late v1 result arrives after re-sign and must NOT touch the current
      (v2) desk state.
    """
    import random as _r
    rng = _r.Random(seed)
    name = "M00"
    unit = (1, 1)
    base = [float(rng.gauss(50, 8)) for _ in range(policy.REFERENCE_SIZE)]
    v1_recs = sorted(Fraction(repr(round(x, 2))) for x in base)
    # v2 re-signed from a fresh confirmed sample of the same normal law
    v2_recs = sorted(Fraction(repr(round(x, 2))) for x in
                     [float(rng.gauss(50, 8)) for _ in range(policy.REFERENCE_SIZE)])

    lib = ReferenceLibrary()
    ref1 = build_version(name, "v1", 1, 1, cosigned_at=100, readings=v1_recs)
    lib.add(ref1)
    eng = CalibrationEngine(lib, problem_id="resign")

    # pre-resign reading: extreme -> alarm under v1
    pre = eng.process_reading(name, "PRE-1", 10**6, unit, clock=120)
    # re-sign v2 at 500
    ref2 = build_version(name, "v2", 1, 1, cosigned_at=500, readings=v2_recs)
    lib.add(ref2)
    # post-resign reading: same value class, now graded under v2
    post = eng.process_reading(name, "POST-1", 10**6, unit, clock=520)

    old_receipt = eng.lookup_receipt(pre.recheck) if pre.recheck else None

    # late result for the v1 round arrives after re-signing
    if pre.recheck:
        applied = eng.record_result(pre.recheck, {"lab": "reviewed", "ok": True},
                                    late=True)
    else:
        applied = False

    new_round = eng.rounds.get((name, "v2", "resign"))
    new_round_receipts = len(new_round.receipts) if new_round else 0

    return ResignReport(
        machine=name,
        first_usable_clock=lib.first_usable_delay(name) or 100,
        resign_clock=500,
        pre_reads_version={pre.reading_id: pre.version},
        post_reads_version={post.reading_id: post.version},
        old_receipt_retrievable=old_receipt is not None,
        old_receipt_missing_after=(
            old_receipt is not None and eng.lookup_receipt(pre.recheck) is None
        ),
        late_result_applied_to_current=applied,
        new_round_receipts=new_round_receipts,
    )
