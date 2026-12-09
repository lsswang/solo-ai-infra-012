"""Versioned reference library.

A *machine reference* is a confirmed normal set of exactly 999 readings,
expressed in the machine's own unit.  We keep every signed-off version so that:

  * a recheck issued under an old version stays retrievable by its old version
    name even after re-signing;
  * readings received after a re-signing are graded under the new version;
  * a late-arriving result produced for an old version cannot retroactively
    change the current round's desk handling.

A machine with no confirmed 999-record reference is explicitly *uncalibrated*
and is never graded off another machine's reference.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Dict, List, Optional, Sequence, Tuple

from .canon import Canonical, normalize_reading

REFERENCE_SIZE = 999


class Uncalibrated(Exception):
    """Raised when a machine has no usable confirmed reference at all."""


@dataclass(frozen=True, slots=True)
class ReferenceVersion:
    machine: str
    version: str
    unit_num: int
    unit_den: int
    cosigned_at: int  # logical clock at which this version became usable
    n_records: int
    # canonical ratios, ascending; computed once at load.
    canon: Tuple[Fraction, ...]

    @property
    def scale(self) -> Fraction:
        return Fraction(self.unit_num, self.unit_den)

    def compatible(self, reading_unit: Tuple[int, int]) -> bool:
        """A reading expressed in any unit is normalisable to canonical; the
        unit only affects the representation, never the decision, so this is
        always True for valid units."""
        num, den = reading_unit
        return num > 0 and den > 0


def build_version(
    machine: str,
    version: str,
    unit_num: int,
    unit_den: int,
    cosigned_at: int,
    readings: Sequence,
) -> ReferenceVersion:
    if len(readings) != REFERENCE_SIZE:
        raise ValueError(
            f"{machine}/{version}: reference must have exactly "
            f"{REFERENCE_SIZE} confirmed records, got {len(readings)}"
        )
    scale = Fraction(unit_num, unit_den)
    canon: List[Fraction] = []
    for r in readings:
        c: Canonical = normalize_reading(r, scale)
        canon.append(c.rational)
    canon.sort()
    return ReferenceVersion(
        machine=machine,
        version=version,
        unit_num=unit_num,
        unit_den=unit_den,
        cosigned_at=cosigned_at,
        n_records=len(canon),
        canon=tuple(canon),
    )


@dataclass
class ReferenceLibrary:
    """All confirmed reference versions, keyed by ``(machine, version)``."""

    versions: Dict[Tuple[str, str], ReferenceVersion] = field(default_factory=dict)
    # active version name per machine (latest cosigned)
    active: Dict[str, str] = field(default_factory=dict)
    # machines that are declared present but uncalibrated
    uncalibrated: set = field(default_factory=set)

    def add(self, ref: ReferenceVersion) -> None:
        key = (ref.machine, ref.version)
        self.versions[key] = ref
        cur = self.active.get(ref.machine)
        if cur is None or ref.cosigned_at >= self.versions[(ref.machine, cur)].cosigned_at:
            self.active[ref.machine] = ref.version

    def add_uncalibrated(self, machine: str) -> None:
        self.uncalibrated.add(machine)

    def is_calibrated(self, machine: str) -> bool:
        return machine in self.active

    def get(self, machine: str, version: Optional[str] = None) -> ReferenceVersion:
        if machine in self.uncalibrated and machine not in self.active:
            raise Uncalibrated(machine)
        if version is None:
            version = self.active.get(machine)
        if version is None:
            raise Uncalibrated(machine)
        try:
            return self.versions[(machine, version)]
        except KeyError:
            raise Uncalibrated(f"{machine}@{version}")

    def active_version(self, machine: str) -> ReferenceVersion:
        return self.get(machine, None)

    def version_for_time(self, machine: str, clock: int) -> ReferenceVersion:
        """The version in force at a given logical clock.

        Selects the latest cosigned version with ``cosigned_at <= clock``.
        If none is usable yet, ``Uncalibrated``.
        """
        candidates = [
            v
            for (m, _), v in self.versions.items()
            if m == machine and v.cosigned_at <= clock
        ]
        if not candidates:
            raise Uncalibrated(machine)
        return max(candidates, key=lambda v: (v.cosigned_at, v.version))

    def first_usable_delay(self, machine: str) -> Optional[int]:
        """Clock of first usable version minus the machine's origin (0)."""
        vs = [v.cosigned_at for (m, _), v in self.versions.items() if m == machine]
        return min(vs) if vs else None
