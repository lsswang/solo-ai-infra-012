"""Exact canonicalisation and reference-consultation primitives.

Everything here is exact rational arithmetic on purpose.  The acceptance
contract asks for *precise* counts ("逐条核对正常参考中有多少记录至少与新读数
一样高"), so binary floats never decide an equality / ordering question that
feeds a recheck decision.

Units are exact **scale factors**: a reading ``x`` in a unit whose factor is
``u`` (the unit's value on the canonical axis) has canonical value
``x * u``.  ``u`` is a :class:`Fraction`, so ratios are exact: a reading of
``0.1`` in a 10x-finer unit and ``1`` in the coarser unit are literally the
same canonical ``Fraction``.  A rational reading times a rational scale is
always rational —— hence every canonical is exact and equality is a plain
exact comparison, independent of record order.

Floats are accepted by taking their shortest decimal representation
(``repr``), which is a terminating rational; that is what makes two readings
generated from the same decimal string produce the same canonical value and
therefore the same risk.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from fractions import Fraction
from typing import Sequence, Tuple

# Risk-distance thresholds expressed in units of the MANY (how many of the
# 999 reference records are ``>= new reading``).  Small ``many``  =>  reading
# sits deep in the upper tail  =>  riskier.  Fixed and unit-independent, so a
# unit change can never re-grade the same physical reading.
RISK_THRESHOLDS: Tuple[int, ...] = (12, 25, 50, 200)
RISK_NAMES: Tuple[str, ...] = ("clean", "watch", "recheck", "urgent", "critical")


@dataclass(frozen=True, slots=True)
class Canonical:
    """An exact canonical reading on the machine's reference axis."""

    rational: Fraction
    exact: bool = True
    err: Fraction = Fraction(0)

    @property
    def key(self) -> Fraction:
        return self.rational

    def text(self) -> str:
        return f"{self.rational.numerator}/{self.rational.denominator}"


def to_fraction(value) -> Fraction:
    """Exact rational for a reading.

    ``int`` / ``Fraction`` / ``str`` are exact as given.  A ``float`` is read
    via its shortest decimal ``repr`` (a terminating rational).  This is the
    only place float inputs are touched.
    """
    if isinstance(value, Fraction):
        return value
    if isinstance(value, bool):  # guard: bool is an int subclass
        raise TypeError("bool is not a reading")
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, str):
        return Fraction(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise ValueError("non-finite reading")
        return Fraction(repr(value))
    return Fraction(value)


def normalize_reading(value, scale: Fraction = Fraction(1)) -> Canonical:
    """Normalise one raw reading into the canonical reference scale."""
    return Canonical(to_fraction(value) * Fraction(scale), True, Fraction(0))


def plateau_size(refs: Sequence[Fraction], c: Canonical) -> int:
    """How many reference records are exactly equal to the canonical value.

    This is the length of the plateau (tie group) the reading falls on.  It
    depends only on the sorted reference set and the value, never on the order
    records were written in.
    """
    return bisect_right(refs, c.rational) - bisect_left(refs, c.rational)


def count_at_least(refs: Sequence[Fraction], c: Canonical) -> Tuple[int, int]:
    """Exact ``(#refs >= value, #refs < value)`` for a canonical reading."""
    below = bisect_left(refs, c.rational)
    many = len(refs) - below
    return many, below


class RefIndex:
    """Order-statistics index over a reference set using exact integer keys.

    Every reference value and every reading is a rational; comparing them with
    :class:`Fraction` is correct but slow when called ~10^5 times.  Because the
    reference set is fixed, we reduce all reference values to integers on a
    common grid ``D = lcm(denominators)`` once.  A reading is on the grid iff
    ``value*D`` is an integer —— for decimal (terminating) readings and integer
    unit factors this is always true, and we bisect over plain ``int`` keys.
    Readings off the grid (non-terminating rationals) fall back to an exact
    :class:`Fraction` bisect, so correctness is never traded for speed.
    """

    __slots__ = ("refs", "D", "keys")

    def __init__(self, refs: Sequence[Fraction]):
        self.refs = tuple(refs)
        D = 1
        for r in self.refs:
            d = r.denominator
            D = D * d // math.gcd(D, d)
        # Bound the grid so pathological denominators do not explode.
        if D > 10**18:
            self.D = 0
            self.keys = ()
        else:
            self.D = D
            self.keys = tuple(int(r * D) for r in self.refs)

    def count_at_least(self, c: Canonical) -> Tuple[int, int]:
        if self.D:
            v = c.rational * self.D
            if v.denominator == 1:
                k = v.numerator
                below = bisect_left(self.keys, k)
                return len(self.keys) - below, below
        below = bisect_left(self.refs, c.rational)
        return len(self.refs) - below, below

    def plateau(self, c: Canonical) -> int:
        if self.D:
            v = c.rational * self.D
            if v.denominator == 1:
                k = v.numerator
                return bisect_right(self.keys, k) - bisect_left(self.keys, k)
        return bisect_right(self.refs, c.rational) - bisect_left(self.refs, c.rational)

    def consult(self, value, scale: Fraction = Fraction(1)):
        c = normalize_reading(value, scale)
        many, below = self.count_at_least(c)
        return c, many, below, risk_from_count(many), self.plateau(c)


def off_scale(refs: Sequence[Fraction], c: Canonical) -> Tuple[int, int, int]:
    """Boundary diagnostics relative to ``[min_ref, max_ref]``.

    Returns ``(above_max, below_min, plateau)`` where ``above_max`` is #refs
    strictly greater than the highest reference record (always 0 by
    definition) and we instead report the reading's relation to the reference
    range:
      * ``above_max`` = 1 if reading is strictly above every reference record,
      * ``below_min`` = 1 if reading is strictly below every reference record,
      * ``plateau``   = #refs exactly equal to the reading.

    Used only for the boundary-acceptance tests; the recheck decision itself
    comes from :func:`count_at_least`.
    """
    above = 1 if c.rational > refs[-1] else 0
    below = 1 if c.rational < refs[0] else 0
    return above, below, plateau_size(refs, c)


@dataclass(frozen=True, slots=True)
class Risk:
    """Comparable risk derived from an exact count.

    ``many`` is #confirmed reference records >= the new reading.  The scalar
    ``level`` is monotone non-increasing in ``many`` and the ``score`` is
    monotone non-decreasing in risk, so a reading that is *less extreme* can
    never grade as *more* risky than a more extreme one.
    """

    many: int
    level: int
    level_name: str

    @property
    def score(self) -> int:
        return self.level

    def as_dict(self) -> dict:
        return {"many": self.many, "score": self.score,
                "level": self.level, "level_name": self.level_name}


def risk_from_count(many: int) -> Risk:
    # ``many`` small == deep in the upper tail == risky.  Count how many
    # thresholds the count reaches; more reached means *less* risky.
    #   many >= 200            -> clean      (severity 0)
    #   50 <= many < 200       -> watch      (severity 1)
    #   25 <= many < 50        -> suspect    (severity 2)
    #   12 <= many < 25        -> recheck    (severity 3)
    #   many < 12              -> critical   (severity 4)
    passed = sum(1 for thr in RISK_THRESHOLDS if many >= thr)
    severity = len(RISK_THRESHOLDS) - passed
    return Risk(many=many, level=severity, level_name=RISK_NAMES[severity])


def consult_reference(
    refs: Sequence[Fraction], value, scale: Fraction = Fraction(1)
) -> Tuple[Canonical, int, int, Risk, int]:
    """One reference consultation on a raw reference sequence.

    Returns ``(canonical, many, below, risk, plateau)``.  Hot loops should use
    :class:`RefIndex` instead to avoid rebuilding the grid each call.
    """
    c = normalize_reading(value, scale)
    many, below = count_at_least(refs, c)
    return c, many, below, risk_from_count(many), plateau_size(refs, c)
