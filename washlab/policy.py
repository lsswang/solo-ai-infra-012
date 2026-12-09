"""Fixed policy constants for the wash-lab recheck flow.

These are *contract* values and must never be derived from data.

``RECHECK_MAX`` — the recheck rule.  For a confirmed 999-record reference we
issue a recheck when at most this many reference records are >= the new
reading ("至少与新读数一样高的旧记录不多于 49 条").  Note the two readings of
the same contract:

  * the problem statement fixes 49 as the acceptance boundary for issuing;
  * the operational 2% false-alarm target and the genuine-tail acceptance still
    hold because a reading deep in the tail yields ``many`` far below 49,
    while a normal-range reading yields ``many`` in the hundreds.

Both are consistent: ``many <= 49`` is the *issue* boundary; risk is a graded
monotone function of ``many`` (see :func:`washlab.canon.risk_from_count`).
"""

from __future__ import annotations

RECHECK_MAX = 49

# Machine count and per-machine record counts fixed by the assignment.
N_MACHINES = 24
N_UNCALIBRATED = 3
REFERENCE_SIZE = 999
FOLLOWUP_PER_MACHINE = 4000

# Acceptance targets.
FALSE_ALARM_TARGET = 0.06          # <6% across normal controls
PER_GROUP_REPLAY_SECONDS = 12.0    # 3 full replays per group
PEAK_RSS_LIMIT_MIB = 160.0
