# Wash-lab calibration / evaluation report

24 calibrated machines (+3 uncalibrated), 999 confirmed reference records and 4000 follow-up readings each; issue recheck when #refs >= reading is <= 49.

| group | seed | readings | rechecks | rate | receipts | extreme alarmed | ties ok | order-inv | replay aligned | max s |
|---|---|---|---|---|---|---|---|---|---|---|
| normal | 5001 | 96000 | 4824 | 0.0503 | 4824 | 26/26 | True | True | True | 1.15 |
| upper | 5002 | 96000 | 54992 | 0.5728 | 54992 | 48043/48043 | True | True | True | 1.245 |
| tie_discrete | 5003 | 96000 | 24 | 0.0003 | 24 | 24/24 | True | True | True | 0.999 |
| mixed | 5004 | 96000 | 18349 | 0.1911 | 18349 | 7435/7435 | True | True | True | 1.174 |

## Acceptance metrics
- true false-alarm rate (anomaly-free group): **0.0503** (target < 0.06) -> True
- extreme readings all alarmed: **True**
- equal-reading/plateau handling consistent: **True**
- order invariance (resorted records change nothing): **True**
- 3x replay exact alignment (risk order + results): **True**
- every group replay < 12.0s: **True**
- first usable delay after re-sign: **100** logical clocks
- peak RSS: **94.0 MiB** (budget < 160.0 MiB) -> True
- re-sign: old receipt retrievable **True**, late old-version result applied to current desk **False**
