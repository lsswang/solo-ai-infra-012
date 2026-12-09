"""Synthetic wash-lab data generator.

Four groups over the **same 24 calibrated machines** (999 confirmed normal
records + 4000 follow-up readings each), plus *uncalibrated* devices that are
present but must never be graded nor borrow another machine's reference.

Groups, each from an **independent seed**:

* ``normal``       – follow-up drawn from the same normal law as the reference;
                     used to measure the false-alarm rate.
* ``upper``        – a large fraction far above the reference high end;
                     proves extreme readings actually raise alarms.
* ``tie_discrete`` – a heavily quantised, tie-rich integer lattice; proves
                     equal scores get equal handling and order never changes
                     who is rechecked.
* ``mixed``        – realistic blend, used for cross-seed replay alignment.

**Units.** Each machine selects a reference unit factor ``u_ref`` and a
reading unit factor ``u_read`` (exact integer ratios, sometimes equal and
sometimes different).  A *canonical* value ``v`` is stored in the reference as
``v / u_ref`` and in a reading as ``v / u_read``; the engine multiplies each
raw value by its own unit factor to recover ``v``.  So both the reference and
the follow-up readings undergo an order- and tie-preserving unit conversion,
and a reading equal to a reference canonically lands on exactly the same
:class:`Fraction` regardless of the two units.

All canonical values are exact decimal rationals and raw values are their
exact quotients by integer factors, so "same reading" is exact equality —— ties
survive unit conversion and record order.
"""

from __future__ import annotations

import random
from fractions import Fraction
from typing import List, NamedTuple, Optional, Tuple

from . import policy

# Machine unit factors, interleaved so cross-unit conversion is exercised.
UNIT_FACTORS = [(1, 1), (10, 1), (2, 1), (5, 1), (100, 1), (4, 1)]
DECIMAL_PLACES = 2


class Reading(NamedTuple):
    reading_id: str
    value: Fraction          # raw, in the machine's reading unit
    specimen: Optional[str]  # shared physical specimen id, or None


class Machine(NamedTuple):
    name: str
    ref_unit: Tuple[int, int]    # exact factor of the reference's unit
    read_unit: Tuple[int, int]   # exact factor of the follow-up's unit
    reference: Optional[List[Fraction]]   # raw values in ref_unit; None => uncalibrated
    readings: List[Reading]               # raw values in read_unit


def _dec(x: float, places: int = DECIMAL_PLACES) -> Fraction:
    return Fraction(repr(round(x, places)))


def _in_unit(canon: Fraction, unit: Tuple[int, int]) -> Fraction:
    """Express a canonical value in a unit whose factor is ``unit``."""
    return canon / Fraction(*unit)


def build_group(kind: str, seed: int, ref_seed: Optional[int] = None) -> Tuple[List[Machine], List[str]]:
    """Return ``(machines, uncalibrated_names)``.

    ``ref_seed`` (if given) fixes the confirmed reference set independently of
    the reading ``seed``, so three replays can use *different reading seeds*
    against the *same* reference ("固定参考档后使用不同种子").  When ``None`` the
    reference is derived from ``seed`` as before.
    """
    rng = random.Random(seed)
    machines: List[Machine] = []
    uncal: List[str] = []

    for mi in range(policy.N_MACHINES):
        name = f"M{mi:02d}"
        u_ref = UNIT_FACTORS[mi % len(UNIT_FACTORS)]
        # Sometimes grade in a different unit than the reference.
        u_read = UNIT_FACTORS[(mi + 3) % len(UNIT_FACTORS)]

        # Reference draws come from a *separate* per-machine stream keyed by
        # ref_seed, so a different reading seed can reuse the identical
        # reference.  Readings then follow that same normal law (a "normal"
        # reading is one drawn from the machine's confirmed reference law),
        # which keeps the false-alarm rate independent of the reading seed.
        ref_rng_m = random.Random((ref_seed if ref_seed is not None else seed) * 1009 + mi)
        ref_loc = 50.0 + ref_rng_m.uniform(-6, 6)
        ref_sd = 8.0 + ref_rng_m.uniform(-1.5, 1.5)
        ref_canon = [_dec(ref_rng_m.gauss(ref_loc, ref_sd))
                     for _ in range(policy.REFERENCE_SIZE)]
        ref_raw = [_in_unit(v, u_ref) for v in ref_canon]

        readings = _make_readings(kind, rng, ref_loc, ref_sd, mi, u_read)
        machines.append(Machine(name, u_ref, u_read, ref_raw, readings))

    # Present-but-uncalibrated devices: reference is None.
    for ui in range(policy.N_UNCALIBRATED):
        name = f"U{ui:02d}"
        uncal.append(name)
        rng_u = random.Random(seed * 7919 + ui)
        loc = 50.0 + rng_u.uniform(-6, 6)
        sd = 8.0 + rng_u.uniform(-1.5, 1.5)
        u_read = UNIT_FACTORS[(policy.N_MACHINES + ui) % len(UNIT_FACTORS)]
        readings = [
            Reading(f"U{ui:02d}-{j:05d}", _in_unit(_dec(rng_u.gauss(loc, sd)), u_read), None)
            for j in range(policy.FOLLOWUP_PER_MACHINE)
        ]
        machines.append(
            Machine(name, u_read, u_read, None, readings)
        )

    _plant_cross_machine_specimens(rng, machines)
    return machines, uncal


def _reading_id(mi: int, j: int) -> str:
    return f"R{mi:02d}-{j:05d}"


def _make_readings(kind, rng, loc, sd, mi, u_read) -> List[Reading]:
    n = policy.FOLLOWUP_PER_MACHINE
    out: List[Reading] = []

    def add(canon: Fraction, specimen: Optional[str] = None) -> None:
        raw = _in_unit(canon, u_read)
        out.append(Reading(_reading_id(mi, len(out)), raw, specimen))

    if kind == "normal":
        for _ in range(n - 4):
            add(_dec(rng.gauss(loc, sd)))
        add(Fraction(10**9))          # far above reference max
        add(Fraction(-10**9))         # far below reference min
        add(_dec(loc))
        add(_dec(loc))                # exact duplicate -> plateau

    elif kind == "upper":
        n_tail = int(n * 0.55)
        for _ in range(n_tail):
            add(_dec(rng.gauss(loc + 6 * sd, sd)))
        for _ in range(n - n_tail - 4):
            add(_dec(rng.gauss(loc, sd)))
        add(Fraction(10**9))
        add(Fraction(-10**9))
        add(_dec(loc + 9 * sd))
        add(_dec(loc - 9 * sd))

    elif kind == "tie_discrete":
        # Heavy ties: integer lattice; discretisation coarse vs sd -> huge plateaus.
        base = int(round(loc))
        span = max(3, int(round(sd)))
        choices = [base + d for d in range(-span, span + 1)]
        for _ in range(n - 4):
            add(Fraction(rng.choice(choices)))
        add(Fraction(max(choices) + 50))
        add(Fraction(min(choices) - 50))
        add(Fraction(base) + Fraction(1, 2))
        add(Fraction(base) + Fraction(1, 2))

    elif kind == "mixed":
        n_norm = int(n * 0.80)
        n_tail = int(n * 0.15)
        for _ in range(n_norm):
            add(_dec(rng.gauss(loc, sd)))
        for _ in range(n_tail):
            add(_dec(rng.gauss(loc + 4.5 * sd, sd)))
        for _ in range(n - n_norm - n_tail - 4):
            add(_dec(rng.gauss(loc, sd)))
        add(Fraction(10**9))
        add(Fraction(-10**9))
        add(_dec(loc))
        add(_dec(loc))

    else:
        raise ValueError(kind)

    return out


def _plant_cross_machine_specimens(rng: random.Random, machines: List[Machine]) -> None:
    """Make the same specimen id appear on 2 machines.

    Reading ids stay distinct (counts remain 逐条); only the specimen id is
    shared, and it is graded under each machine's own reference.
    """
    calibrated = [m for m in machines if m.reference is not None]
    for k in range(6):
        sid = f"SPEC-{k:03d}"
        a, b = rng.sample(calibrated, 2)
        ia = rng.randrange(len(a.readings))
        ib = rng.randrange(len(b.readings))
        ra, rb = a.readings[ia], b.readings[ib]
        a.readings[ia] = Reading(ra.reading_id, ra.value, sid)
        b.readings[ib] = Reading(rb.reading_id, rb.value, sid)


def canonical_reference(m: Machine) -> Optional[List[Fraction]]:
    """Reference values on the canonical axis (for analysis)."""
    if m.reference is None:
        return None
    u = Fraction(*m.ref_unit)
    return sorted(v * u for v in m.reference)
