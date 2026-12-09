"""Command-line entry point: reproducible calibration / evaluation / replay.

Usage::

    python -m washlab run                 # default seeds, full report -> stdout + artifacts
    python -m washlab run --seeds 1 2 3   # fixed reference, different seeds replayed
    python -m washlab selftest            # run the acceptance suite

The JSON report under ``artifacts/report.json`` is the machine-checkable
deliverable; ``report.md`` is the human summary.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

from . import policy
from .pipeline import (
    replay_group, run_group_streaming, order_invariance, resign_scenario,
)


GROUPS = ("normal", "upper", "tie_discrete", "mixed")
DEFAULT_SEEDS = {"normal": 5001, "upper": 5002, "tie_discrete": 5003, "mixed": 5004}


def _vmhwm_mib() -> float:
    try:
        for line in open("/proc/self/status"):
            if line.startswith("VmHWM"):
                return int(line.split()[1]) / 1024.0
    except OSError:
        pass
    import resource
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def _run_one(kind: str, seed: int, times: int, ref_seed=None) -> dict:
    # single graded run -> stats
    s = run_group_streaming(kind, seed, ref_seed=ref_seed)
    # seed-locked replay -> exact alignment + per-replay timing
    rep = replay_group(kind, seed, times=times, ref_seed=ref_seed)
    # order invariance
    oi = order_invariance(kind, seed, ref_seed=ref_seed)
    fa = (s.n_rechecks / s.n_readings) if s.n_readings else 0.0
    return {
        "kind": kind,
        "seed": seed,
        "n_readings": s.n_readings,
        "n_rechecks": s.n_rechecks,
        "false_alarm_or_alarm_rate": round(fa, 5),
        "n_receipts": s.n_receipts,
        "n_extreme": s.n_extreme,
        "n_extreme_alarmed": s.n_extreme_alarmed,
        "extreme_all_alarmed": s.n_extreme_alarmed == s.n_extreme and s.n_extreme > 0,
        "plateau_consistent": s.plateau_consistent,
        "uncalibrated_rejected": s.n_uncalibrated,
        "provenance_complete": s.all_have_provenance,
        "order_invariant": oi,
        "fingerprint": s.fingerprint,
        "replay": {
            "times": rep["times"],
            "aligned": rep["aligned"],
            "elapsed_s": rep["elapsed_s"],
            "max_elapsed_s": rep["max_elapsed_s"],
            "total_elapsed_s": rep["total_elapsed_s"],
            "n_readings": rep["n_readings"],
            "n_rechecks": rep["n_rechecks"],
            "n_receipts": rep["n_receipts"],
        },
    }


def cmd_run(args) -> int:
    # A fixed reference seed anchors every machine's signed-off reference.
    ref_seed = args.ref_seed if args.ref_seed is not None else DEFAULT_SEEDS["mixed"]
    # Different reading seeds, one per replay ("固定参考档后使用不同种子重放三组").
    seeds = args.seeds or [DEFAULT_SEEDS["mixed"], 6004, 7004]

    t0 = time.perf_counter()
    groups = {}
    for kind in GROUPS:
        base_seed = DEFAULT_SEEDS[kind]
        # single graded run + seed-locked replay for alignment
        g = _run_one(kind, base_seed, args.times, ref_seed=None)
        # cross-seed replay against the *fixed* reference: same reference,
        # three different reading seeds -> risk order must still align per seed.
        fixed = []
        for s in seeds:
            rep = replay_group(kind, s, times=args.times, ref_seed=ref_seed)
            fixed.append({
                "seed": s,
                "aligned": rep["aligned"],
                "fingerprint": rep["fingerprint"],
                "max_elapsed_s": rep["max_elapsed_s"],
                "n_readings": rep["n_readings"],
                "n_rechecks": rep["n_rechecks"],
            })
        g["fixed_reference_replays"] = fixed
        groups[kind] = g

    resign = resign_scenario()
    wall = time.perf_counter() - t0
    peak = _vmhwm_mib()

    normal = groups["normal"]
    report = {
        "contract": {
            "machines": policy.N_MACHINES,
            "uncalibrated_devices": policy.N_UNCALIBRATED,
            "reference_size": policy.REFERENCE_SIZE,
            "readings_per_machine": policy.FOLLOWUP_PER_MACHINE,
            "recheck_max": policy.RECHECK_MAX,
            "false_alarm_target": policy.FALSE_ALARM_TARGET,
            "replay_seconds_budget": policy.PER_GROUP_REPLAY_SECONDS,
            "peak_rss_budget_mib": policy.PEAK_RSS_LIMIT_MIB,
        },
        "reference_seed": ref_seed,
        "replay_seeds": seeds,
        "groups": groups,
        "metrics": {
            "true_false_alarm_rate": normal["false_alarm_or_alarm_rate"],
            "false_alarm_within_target": normal["false_alarm_or_alarm_rate"]
            < policy.FALSE_ALARM_TARGET,
            "extreme_all_alarmed": all(g["extreme_all_alarmed"] for g in groups.values()),
            "ties_consistent": all(g["plateau_consistent"] for g in groups.values()),
            "order_invariant": all(g["order_invariant"] for g in groups.values()),
            "replays_aligned": all(g["replay"]["aligned"] for g in groups.values()),
            "fixed_reference_replays_aligned": all(
                all(fr["aligned"] for fr in g["fixed_reference_replays"])
                for g in groups.values()
            ),
            "all_fast_enough": all(
                max([g["replay"]["max_elapsed_s"]] +
                    [fr["max_elapsed_s"] for fr in g["fixed_reference_replays"]])
                < policy.PER_GROUP_REPLAY_SECONDS
                for g in groups.values()
            ),
            "first_usable_delay_clock": resign.first_usable_clock,
            "peak_rss_mib": round(peak, 1),
            "peak_rss_within_budget": peak < policy.PEAK_RSS_LIMIT_MIB,
            "total_wall_s": round(wall, 2),
            "resign": {
                "machine": resign.machine,
                "resign_clock": resign.resign_clock,
                "first_usable_clock": resign.first_usable_clock,
                "old_receipt_retrievable": resign.old_receipt_retrievable,
                "late_result_applied_to_current": resign.late_result_applied_to_current,
                "pre_versions": resign.pre_reads_version,
                "post_versions": resign.post_reads_version,
                "new_round_receipts": resign.new_round_receipts,
            },
        },
    }

    os.makedirs(args.outdir, exist_ok=True)
    rj = os.path.join(args.outdir, "report.json")
    with open(rj, "w") as f:
        json.dump(report, f, indent=2, sort_keys=True)
    rm = os.path.join(args.outdir, "report.md")
    with open(rm, "w") as f:
        f.write(_render_markdown(report))

    print(json.dumps(report["metrics"], indent=2, sort_keys=True))
    print(f"\nwrote {rj} and {rm}  (wall {wall:.2f}s, peak {peak:.1f} MiB)")
    return 0 if _all_accept(report) else 1


def _all_accept(report: dict) -> bool:
    m = report["metrics"]
    return all([
        m["false_alarm_within_target"],
        m["extreme_all_alarmed"],
        m["ties_consistent"],
        m["order_invariant"],
        m["replays_aligned"],
        m["fixed_reference_replays_aligned"],
        m["all_fast_enough"],
        m["peak_rss_within_budget"],
        all(g["provenance_complete"] for g in report["groups"].values()),
        m["resign"]["old_receipt_retrievable"],
        not m["resign"]["late_result_applied_to_current"],
    ])


def _render_markdown(report: dict) -> str:
    lines = ["# Wash-lab calibration / evaluation report", ""]
    c = report["contract"]
    lines.append(
        f"{c['machines']} calibrated machines (+{c['uncalibrated_devices']} "
        f"uncalibrated), {c['reference_size']} confirmed reference records and "
        f"{c['readings_per_machine']} follow-up readings each; issue recheck when "
        f"#refs >= reading is <= {c['recheck_max']}."
    )
    lines.append("")
    lines.append("| group | seed | readings | rechecks | rate | receipts | extreme alarmed | ties ok | order-inv | replay aligned | max s |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for kind, g in report["groups"].items():
        lines.append(
            f"| {kind} | {g['seed']} | {g['n_readings']} | {g['n_rechecks']} | "
            f"{g['false_alarm_or_alarm_rate']:.4f} | {g['n_receipts']} | "
            f"{g['n_extreme_alarmed']}/{g['n_extreme']} | "
            f"{g['plateau_consistent']} | {g['order_invariant']} | "
            f"{g['replay']['aligned']} | {g['replay']['max_elapsed_s']} |"
        )
    m = report["metrics"]
    lines += [
        "",
        "## Acceptance metrics",
        f"- true false-alarm rate (anomaly-free group): **{m['true_false_alarm_rate']:.4f}** "
        f"(target < {c['false_alarm_target']}) -> {m['false_alarm_within_target']}",
        f"- extreme readings all alarmed: **{m['extreme_all_alarmed']}**",
        f"- equal-reading/plateau handling consistent: **{m['ties_consistent']}**",
        f"- order invariance (resorted records change nothing): **{m['order_invariant']}**",
        f"- 3x replay exact alignment (risk order + results): **{m['replays_aligned']}**",
        f"- every group replay < {c['replay_seconds_budget']}s: **{m['all_fast_enough']}**",
        f"- first usable delay after re-sign: **{m['first_usable_delay_clock']}** logical clocks",
        f"- peak RSS: **{m['peak_rss_mib']} MiB** (budget < {c['peak_rss_budget_mib']} MiB) -> "
        f"{m['peak_rss_within_budget']}",
        f"- re-sign: old receipt retrievable **{m['resign']['old_receipt_retrievable']}**, "
        f"late old-version result applied to current desk **{m['resign']['late_result_applied_to_current']}**",
        "",
    ]
    return "\n".join(lines)


def cmd_selftest(args) -> int:
    import subprocess
    return subprocess.call([sys.executable, "-m", "pytest", "-q"],
                           cwd=os.path.dirname(os.path.dirname(__file__)))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="washlab")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="produce the full reproducible report")
    r.add_argument("--seeds", type=int, nargs="+", default=None,
                   help="alternative reading seeds replayed against a fixed reference")
    r.add_argument("--ref-seed", type=int, default=None,
                   help="seed that fixes every machine's confirmed reference")
    r.add_argument("--times", type=int, default=3, help="replays per group")
    r.add_argument("--outdir", default="artifacts")
    r.set_defaults(func=cmd_run)
    s = sub.add_parser("selftest", help="run the acceptance suite")
    s.set_defaults(func=cmd_selftest)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
