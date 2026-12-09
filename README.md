# Wash-lab color test-strip calibration / evaluation / recheck

A locally replayable pipeline for a laundry lab that reads color test strips
batch-by-batch across machines with **different reading units and reference
scales**.  Changing units must never make the same suspicious strip grade
*sensitive-er*, and re-arranging a batch of tied readings must never change
which batch gets rechecked.  This package delivers exactly that with synth data,
exact counting, versioned references, and de-duplicated recheck receipts.

## Quick start

```bash
python -m washlab run            # generate data, evaluate, replay, write artifacts/report.{json,md}
python -m washlab selftest       # run the acceptance suite (pytest)
python -m pytest -q              # same, directly
```

`python -m washlab run` exits non-zero if any acceptance check fails.

## What is measured

For every machine the pipeline keeps a **confirmed 999-record normal reference**
and grades 4,000 follow-up readings.  Grading is one exact consultation of the
reference:

> `many` = how many of the 999 confirmed records are **>= the new reading**
> (逐条核对, precise count), computed with exact rational arithmetic.

A recheck is issued when `many <= 49` (the contract's issue boundary).  The
comparable risk is a fixed, unit-independent, monotone function of `many`:

| many | severity | level name |
|------|----------|------------|
| < 12 | highest (4) | critical |
| 12–24 | 3 | urgent |
| 25–49 | 2 | recheck |
| 50–199 | 1 | watch |
| >= 200 | 0 | clean |

Because the score depends only on `many`, **same reading → same risk**, no
matter the unit, the record order, or how the batch is permuted.

## Groups (independent seeds by default)

| group | seed | purpose |
|-------|------|---------|
| `normal` | 5001 | anomaly-free; measures the **true false-alarm rate** |
| `upper` | 5002 | strong upper-tailed elevation; proves extreme readings alarm |
| `tie_discrete` | 5003 | heavy ties on a discrete lattice; tie handling & order invariance |
| `mixed` | 5004 | realistic blend; cross-seed replay |

`--ref-seed` fixes every machine's confirmed reference; `--seeds` then replays
the same fixed reference under **different reading seeds**.

## Guarantees and where they live

| Requirement | Implementation |
|---|---|
| Precise count of reference records `>= new reading` | `canon.RefIndex` (exact integer-grid keys, `Fraction` fallback) |
| Same reading → same risk | `canon.risk_from_count`, keyed only on `many` |
| Unit conversion keeps order & ties | `synth` stores raw = canonical/unit; engine multiplies by exact unit `Fraction` |
| Ties / equal scores handled identically | exact `Fraction` equality; plateau = exact duplicates |
| Order of records changes nothing | consultation depends only on sorted refs + value; `order_invariance` test |
| Uncalibrated machine stays uncalibrated | `reference.Uncalibrated`; never borrows another machine's reference |
| Every confirmed reading has equipment + reference + record count | `engine.Round.header` / `ReadingResult` provenance |
| Re-signing: old receipts retrievable, new readings use new ref | version pinned by receipt; `version_for_time` |
| Late old-version result cannot touch the current round | `engine.record_result(..., late=...)` returns `False` for old rounds |
| Repeated replay forms one receipt | content-addressed receipt ids keyed on `reading_id`; replay bumps a counter only |
| Boundary cases above max / below min / exact ties / cross-machine specimen / uncalibrated | planted in every group; exercised by tests |

## Performance (measured by `python -m washlab run`)

* each group's full 3× replay finishes in ~1–1.3 s (budget 12 s);
* peak RSS ≈ 94 MiB (budget 160 MiB), measured via `VmHWM`;
* runs are streamed (only digests/counters retained), so memory is bounded
  regardless of the number of replays.

## Layout

```
washlab/
  canon.py      exact counting, unit normalisation, RefIndex, risk
  reference.py  versioned confirmed-reference library, Uncalibrated
  engine.py     CalibrationEngine: grading, receipts, version pinning
  synth.py      synthetic groups + units + boundary cases
  pipeline.py   streaming evaluation, replay, order invariance, re-signing
  policy.py     contract constants (999, 4000, 49, budgets)
  __main__.py   CLI: run / selftest
tests/test_pipeline.py   acceptance & unit tests
artifacts/report.{json,md}  generated deliverable
```
