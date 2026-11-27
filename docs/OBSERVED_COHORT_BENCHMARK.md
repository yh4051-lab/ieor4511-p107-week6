# Historical-lot cohort benchmark

The fixture uses 260 weekday observations for 20 candidate stocks, their 20 replacements and SPY. Prices and dividends are synthetic and generated from a fixed seed. Both versions used draw seed 4511, three longs and three shorts, zero outside gains, Python 3.12 and the same Linux cloud instance with a four-CPU quota.

| Fixed 100-draw case | Before · 1 worker | After · 1 worker | After · 4 workers |
|---|---:|---:|---:|
| Cohort wall time | 7.65 s | 5.91 s | 2.66 s |
| Median standalone matched pair | 76.1 ms | 58.4 ms | 59.5 ms |
| Read local fixture JSON | 5.1 ms | 5.0 ms | 1.9 ms |
| Align price history | 6.8 ms | 5.3 ms | 5.3 ms |
| Serialize compact result JSON | 4.3 ms | 4.1 ms | 4.3 ms |
| Build research ZIP | 42.1 ms | 55.2 ms | 44.8 ms |
| Parent process peak RSS | 29.1 MiB | 30.2 MiB | 30.4 MiB |
| Largest exited child peak RSS | — | — | 25.9 MiB |

The four-worker run was 2.9× as fast as the original serial run for this fixture. The child RSS column measures one process, so it cannot be added to parent RSS to obtain aggregate peak process-pool memory. These are point measurements. Upload parsing is measured from already-local JSON. The cloud proxy returned HTTP 403 for Yahoo Finance, so there is no completed download timing.

All 100 draws matched across versions for ticker selection, completion status and both strategies' terminal wealth and wealth differences. The first five completed pairs also had byte-identical JSON digests for trades, realized tax lots, annual cash taxes and terminal wealth. The benchmark prints both digests and the input-data hash for repeated checks.

A separate Chromium check used 100 draws over 80 synthetic sessions. It measured 10.1 ms for initial results, 10.3 ms for changing the visible page, and 21.4 ms for HTTP response serialization. Each page rendered 50 portfolio rows. A 5,000-draw request was cancelled to exercise the partial-result path. A separate API run verified that its cancelled prefix and export replayed exactly.

## 1,000 paired synthetic draws

The four-worker run over the 260-session fixture finished in 22.38 seconds. It completed 1,000 of 1,000 draws, including 999 unique portfolios. The table describes the fixture's 130/30 harvesting strategy relative to Index.

| Statistic | Result |
|---|---:|
| Mean after-tax wealth difference | $203,045 |
| Median after-tax wealth difference | $178,786 |
| 5th to 95th percentile | −$177,679 to $670,740 |
| Win share among completed draws | 78.3% |
| Conditional 95% Wilson interval | 75.6% to 80.7% |

The synthetic results test the software. The conditional interval covers draw variability for the fixed fixture. A historical study will require a frozen observed snapshot and checks across actual periods and stock pools.

## Reproduce

Run these from the repository root. The before run uses the same benchmark script with the baseline source from commit `8cd0384`.

```sh
before=$(mktemp -d)
git archive 8cd0384 | tar -x -C "$before"
cp tools/benchmark_observed_cohort.py "$before/tools/"
python "$before/tools/benchmark_observed_cohort.py"
python tools/benchmark_observed_cohort.py --workers 1
python tools/benchmark_observed_cohort.py --workers 4
python tools/benchmark_observed_cohort.py --workers 4 --samples 1000
```
