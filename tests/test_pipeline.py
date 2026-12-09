"""Acceptance and unit tests for the wash-lab pipeline.

Run with ``python -m pytest -q``.  The tests are deliberately exact: they
re-derive the "at least as high" count independently from the raw reference
arrays and compare against the engine, so a regression in the exact-count
path is caught rather than papered over.
"""

from __future__ import annotations

import time
import resource
from fractions import Fraction

import pytest

from washlab import policy
from washlab.canon import (
    risk_from_count, normalize_reading, count_at_least, off_scale, plateau_size,
    RefIndex,
)
from washlab.engine import CalibrationEngine
from washlab.reference import (
    ReferenceLibrary, ReferenceVersion, build_version, Uncalibrated,
)
from washlab.pipeline import (
    replay_group, run_group_streaming,
    order_invariance, resign_scenario, load_library,
)
from washlab.synth import build_group, canonical_reference


SEEDS = {"normal": 5001, "upper": 5002, "tie_discrete": 5003, "mixed": 5004}


# ---------------------------------------------------------------------------
# Exact counting basics
# ---------------------------------------------------------------------------
def test_count_at_least_is_independent_of_order():
    refs = sorted(Fraction(x) for x in [1, 2, 2, 3, 5])
    c = normalize_reading(2)
    many, below = count_at_least(refs, c)
    assert many == 4 and below == 1
    # a different arrangement of the same multiset must agree
    import random
    shuffled = refs[:]
    random.Random(7).shuffle(shuffled)
    shuffled_sorted = sorted(shuffled)
    assert count_at_least(shuffled_sorted, c) == (many, below)


def test_equal_reading_equal_risk_and_unit_invariance():
    refs = sorted(Fraction(x) for x in [1, 2, 2, 3, 5])
    # same canonical value reached through different units
    cases = [
        (2, Fraction(1)),
        (Fraction(2), Fraction(1)),
        (20, Fraction(1, 10)),     # 20 in a 0.1-unit == 2 canonical
        ("0.2", Fraction(10)),     # 0.2 in a 10-unit == 2 canonical
        (4.0, Fraction(1, 2)),     # 4.0 in a 0.5-unit == 2 canonical
    ]
    seen = set()
    for value, scale in cases:
        c = normalize_reading(value, scale)
        many, _ = count_at_least(refs, c)
        seen.add((c.rational, many, risk_from_count(many).level))
    assert len(seen) == 1
    assert next(iter(seen))[0] == Fraction(2)


def test_boundaries_above_max_below_min_plateau():
    refs = sorted(Fraction(x) for x in [1, 2, 2, 3, 5])
    above, below, plateau = off_scale(refs, normalize_reading(9))
    assert above == 1 and below == 0 and plateau == 0
    above, below, plateau = off_scale(refs, normalize_reading(0))
    assert above == 0 and below == 1 and plateau == 0
    above, below, plateau = off_scale(refs, normalize_reading(2))
    assert above == 0 and below == 0 and plateau == 2


def test_risk_monotone_in_count():
    # larger ``many`` (less extreme) can never be *more* severe
    prev = risk_from_count(0).level
    for m in range(1, 1000):
        cur = risk_from_count(m).level
        assert cur <= prev
        prev = cur


def test_risk_issue_boundary_matches_contract():
    # many <= 49 -> a recheck is issued; the graded severity at the boundary
    # (49) is the "recheck" level, and it only deepens below it.
    assert risk_from_count(49).level == 2
    assert risk_from_count(50).level == 1
    assert risk_from_count(0).level == 4
    assert risk_from_count(999).level == 0


def test_ref_index_matches_fraction_bisect():
    refs = sorted(Fraction(repr(round(50 + (i % 100) * 0.01, 2))) for i in range(999))
    idx = RefIndex(refs)
    for v in ["10.5", "50.00", "99.0", "100.0", "0.0", "50.01"]:
        c = normalize_reading(v)
        assert idx.count_at_least(c) == count_at_least(refs, c)
        assert idx.plateau(c) == plateau_size(refs, c)


# ---------------------------------------------------------------------------
# Engine behaviours: dedup, version pinning, late results, uncalibrated
# ---------------------------------------------------------------------------
def _make_lib(series, unit=(1, 1), version="v1", clock=0):
    lib = ReferenceLibrary()
    ref = build_version("M", version, unit[0], unit[1], clock, series)
    lib.add(ref)
    return lib


def test_replay_forms_single_receipt_but_distinct_records_are逐条():
    series = [Fraction(i) for i in range(999)]
    eng = CalibrationEngine(_make_lib(series), problem_id="p")
    r1 = eng.process_reading("M", "rec-1", 2000, (1, 1))
    assert r1.recheck is not None
    # replay same record -> same receipt, deduped, count stays 1
    r2 = eng.process_reading("M", "rec-1", 2000, (1, 1))
    assert r2.recheck == r1.recheck and r2.deduped is True
    assert eng.receipt_count() == 1
    # a second *distinct* record at the same value -> its own receipt
    r3 = eng.process_reading("M", "rec-2", 2000, (1, 1))
    assert r3.recheck is not None and r3.recheck != r1.recheck
    assert eng.receipt_count() == 2


def test_uncalibrated_never_borrows_another_machines_reference():
    good = _make_lib([Fraction(i) for i in range(999)])
    lib = ReferenceLibrary()
    for (m, v), ref in good.versions.items():
        lib.add(ref)
    lib.add_uncalibrated("U")
    eng = CalibrationEngine(lib)
    with pytest.raises(Uncalibrated):
        eng.process_reading("U", "u-1", 0, (1, 1))


def test_receipt_has_machine_reference_and_record_count():
    series = [Fraction(i) for i in range(999)]
    eng = CalibrationEngine(_make_lib(series), problem_id="p")
    r = eng.process_reading("M", "x", 2000, (1, 1))
    rec = eng.lookup_receipt(r.recheck)
    assert rec["machine"] == "M"
    assert rec["reference_version"] == "v1"
    assert rec["n_records"] == 999
    assert rec["reference_fingerprint"]


def test_late_old_version_result_cannot_change_current_round():
    series1 = [Fraction(i) for i in range(999)]
    lib = _make_lib(series1, version="v1", clock=100)
    eng = CalibrationEngine(lib, problem_id="p")
    pre = eng.process_reading("M", "pre", 10**6, (1, 1), clock=120)
    assert pre.version == "v1" and pre.recheck
    # re-sign v2
    lib.add(build_version("M", "v2", 1, 1, 500, [Fraction(i) for i in range(999)]))
    post = eng.process_reading("M", "post", 10**6, (1, 1), clock=520)
    assert post.version == "v2"
    # old receipt still retrievable by old version, after re-sign
    assert eng.lookup_receipt(pre.recheck)["reference_version"] == "v1"
    # late v1 result must not touch current (v2) desk state
    assert eng.record_result(pre.recheck, {"ok": True}, late=True) is False


def test_ressigned_readings_use_new_version_and_receipt_keeps_old():
    lib = _make_lib([Fraction(i) for i in range(999)], version="v1", clock=100)
    eng = CalibrationEngine(lib, problem_id="p")
    pre = eng.process_reading("M", "pre", 10**6, (1, 1), clock=120)
    lib.add(build_version("M", "v2", 1, 1, 500, [Fraction(i) for i in range(999)]))
    late = eng.process_reading("M", "old-clock", 10**6, (1, 1), clock=130)
    assert late.version == "v1"
    new = eng.process_reading("M", "post", 10**6, (1, 1), clock=520)
    assert new.version == "v2"


# ---------------------------------------------------------------------------
# Group-level acceptance (streaming: bounded memory)
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module", params=list(SEEDS))
def summary(request):
    kind = request.param
    return run_group_streaming(kind, SEEDS[kind])


def _independent_count_at_least(ref_canon_sorted, value_in_read_unit, read_unit):
    """Independent oracle: exact ``Fraction`` bisect on the canonical reference.

    This is a *different implementation path* from the engine's integer-key
    index, so it catches key-construction regressions.  ``ref_canon_sorted``
    must be sorted ascending.
    """
    from bisect import bisect_left
    canon = value_in_read_unit * Fraction(*read_unit)
    return len(ref_canon_sorted) - bisect_left(ref_canon_sorted, canon)


def test_all_readings_exact_counts_match_independent_recount():
    """逐笔回查: recompute every follow-up count independently, per group."""
    for kind, seed in SEEDS.items():
        machines, _ = build_group(kind, seed)
        lib = load_library(machines)
        eng = CalibrationEngine(lib, problem_id=f"verify-{kind}")
        ref_canon = {m.name: canonical_reference(m) for m in machines}  # sorted
        n_checked = 0
        n_exhaustive = 0
        for m in machines:
            if m.reference is None:
                continue
            for idx, rd in enumerate(m.readings):
                r = eng.process_reading(m.name, rd.reading_id, rd.value, m.read_unit)
                expected = _independent_count_at_least(
                    ref_canon[m.name], rd.value, m.read_unit
                )
                assert r.many == expected, (kind, r.reading_id, r.many, expected)
                assert r.many + r.below == policy.REFERENCE_SIZE
                # Spot-check a sample by literal line-by-line comparison.
                if idx < 64:
                    canon = rd.value * Fraction(*m.read_unit)
                    literal = sum(1 for z in ref_canon[m.name] if z >= canon)
                    assert literal == expected
                    n_exhaustive += 1
                n_checked += 1
        assert n_checked == policy.N_MACHINES * policy.FOLLOWUP_PER_MACHINE
        assert n_exhaustive >= 64


def test_extreme_readings_actually_alarm(summary):
    assert summary.n_extreme > 0
    assert summary.n_extreme_alarmed == summary.n_extreme, summary.kind


def test_normal_false_alarm_rate_under_6pct():
    s = run_group_streaming("normal", SEEDS["normal"])
    rate = s.n_rechecks / s.n_readings
    assert rate < policy.FALSE_ALARM_TARGET
    assert s.n_extreme_alarmed == s.n_extreme


def test_upper_tail_produces_many_alarms():
    s = run_group_streaming("upper", SEEDS["upper"])
    assert s.n_rechecks > 20000


def test_ties_handled_identically(summary):
    assert summary.plateau_consistent, summary.kind


def test_every_result_has_equipment_reference_and_record_count(summary):
    assert summary.all_have_provenance, summary.kind
    assert summary.n_readings == policy.N_MACHINES * policy.FOLLOWUP_PER_MACHINE


def test_uncalibrated_machines_are_explicit_and_never_graded(summary):
    # every uncalibrated machine's every reading was rejected; none graded
    assert summary.n_uncalibrated == policy.N_UNCALIBRATED * policy.FOLLOWUP_PER_MACHINE
    assert summary.n_readings == policy.N_MACHINES * policy.FOLLOWUP_PER_MACHINE


def test_reading_the_same_value_in_different_unit_yields_same_decision():
    # pick a tie-rich reading and re-grade the same physical value in a
    # rescaled unit; the decision must not move.
    machines, _ = build_group("tie_discrete", SEEDS["tie_discrete"])
    lib = load_library(machines)
    eng = CalibrationEngine(lib)
    by_name = {m.name: m for m in machines}
    checked = 0
    for m in machines:
        if m.reference is None:
            continue
        for rd in m.readings[:50]:
            r = eng.process_reading(m.name, rd.reading_id, rd.value, m.read_unit)
            k = 3
            physical = rd.value * Fraction(*m.read_unit)
            value2 = physical / (Fraction(*m.read_unit) * k)
            r2 = eng.process_reading(
                m.name, rd.reading_id + "#u", value2,
                (m.read_unit[0] * k, m.read_unit[1]),
            )
            assert r2.many == r.many and r2.risk.level == r.risk.level
            checked += 1
    assert checked > 100


def test_order_invariance_changes_no_decision():
    assert order_invariance("normal", SEEDS["normal"])
    assert order_invariance("tie_discrete", SEEDS["tie_discrete"])


def test_fixed_reference_stable_across_reading_seeds():
    """Same ref_seed + different reading seeds -> identical reference."""
    from washlab.engine import reference_fingerprint
    ref_seed = 5004
    fps = []
    for rs in (5004, 6004, 7004):
        machines, _ = build_group("mixed", rs, ref_seed=ref_seed)
        lib = load_library(machines)
        fps.append(tuple(reference_fingerprint(lib.get(m.name))
                         for m in machines if m.reference is not None))
    assert fps[0] == fps[1] == fps[2]


def test_cross_machine_specimen_graded_under_own_reference():
    machines, _ = build_group("mixed", SEEDS["mixed"])
    from collections import defaultdict
    hosts = defaultdict(list)
    for m in machines:
        for rd in m.readings:
            if rd.specimen:
                hosts[rd.specimen].append(m.name)
    lib = load_library(machines)
    eng = CalibrationEngine(lib)
    graded = 0
    for m in machines:
        if m.reference is None:
            continue
        for rd in m.readings:
            if rd.specimen and len(hosts[rd.specimen]) > 1:
                r = eng.process_reading(m.name, rd.reading_id, rd.value, m.read_unit)
                assert r.machine == m.name
                assert r.version == "v1"
                assert r.n_records == policy.REFERENCE_SIZE
                graded += 1
    assert graded >= 12


# ---------------------------------------------------------------------------
# Replay alignment and resource budget
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("kind", list(SEEDS))
def test_replay_three_times_aligns_exactly(kind):
    r = replay_group(kind, SEEDS[kind], times=3)
    assert r["aligned"] is True
    assert r["times"] == 3
    assert r["max_elapsed_s"] < policy.PER_GROUP_REPLAY_SECONDS


def test_full_batch_replay_creates_no_new_receipts():
    """Grading the whole group, then replaying it into the *same* engine, must
    leave the receipt count unchanged (重复重放只形成一个复检回执)."""
    machines, _ = build_group("tie_discrete", SEEDS["tie_discrete"])
    lib = load_library(machines)
    eng = CalibrationEngine(lib, problem_id="batch")
    first = []
    for m in machines:
        if m.reference is None:
            continue
        for rd in m.readings:
            first.append(eng.process_reading(m.name, rd.reading_id, rd.value, m.read_unit))
    n1 = eng.receipt_count()
    n_issued = sum(1 for r in first if r.recheck)
    assert n1 == n_issued  # one receipt per issued record, no more

    deduped = 0
    for m in machines:
        if m.reference is None:
            continue
        for rd in m.readings:
            r = eng.process_reading(m.name, rd.reading_id, rd.value, m.read_unit)
            if r.recheck and r.deduped:
                deduped += 1
    assert eng.receipt_count() == n1
    assert deduped == n_issued  # every issued record was recognised as a replay


def test_first_usable_delay_reported():
    rep = resign_scenario()
    assert rep.first_usable_clock == 100
    assert rep.old_receipt_retrievable is True
    assert rep.late_result_applied_to_current is False


def test_peak_rss_under_budget_for_worst_group():
    """The heavy 'upper' group must stay under 160 MiB in a fresh process.

    Measured in a subprocess because ``ru_maxrss`` is a high-water mark for the
    whole test session and would otherwise include earlier fixtures.
    """
    import subprocess, sys, json
    code = r'''
import json
from washlab.pipeline import replay_group

def vmhwm_mib():
    for line in open("/proc/self/status"):
        if line.startswith("VmHWM"):
            return int(line.split()[1]) / 1024.0
    raise RuntimeError("no VmHWM")

r = replay_group("upper", 5002, times=3)
print(json.dumps({"peak_mib": vmhwm_mib(), "max_s": r["max_elapsed_s"],
                  "aligned": r["aligned"]}))
'''
    out = subprocess.run([sys.executable, "-c", code], capture_output=True,
                         text=True, timeout=60, cwd="/workspace")
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout.strip().splitlines()[-1])
    assert res["peak_mib"] < policy.PEAK_RSS_LIMIT_MIB, res
    assert res["aligned"] is True
    assert res["max_s"] < policy.PER_GROUP_REPLAY_SECONDS
