"""Benchmark fixed synthetic portfolios, including a trade and tax parity digest."""
import argparse
from datetime import date, timedelta
import hashlib
import io
import json
from pathlib import Path
import random
import statistics
import sys
from time import perf_counter
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'web'))
from p107 import studies
from p107.market_data import history_data_sha
from p107.observed_engine import simulate_observed
from p107.observed_studies import observed_defaults, run_observed_study, strategy_config
from server import study_zip


def fixture(sessions):
    config = observed_defaults()
    start = date(2019, 1, 2)
    dates = []
    while len(dates) < sessions:
        if start.weekday() < 5:
            dates.append(start.isoformat())
        start += timedelta(days=1)
    config.update(start_date=dates[0], end_date=dates[-1], outside_gain_events=[])
    names = sorted([*config['universe'], *config['replacement_tickers'], config['benchmark']])
    history = dict(dates=dates, prices={}, splits={}, dividends={},
                   metadata=dict(source='synthetic benchmark fixture v1'))
    rng = random.Random(97531)
    for name in names:
        prices = [100.0]
        for _ in dates[1:]:
            prices.append(round(prices[-1] * (1 + rng.uniform(-.035, .036)), 4))
        history['prices'][name] = prices
        history['splits'][name] = [0.0] * sessions
        history['dividends'][name] = [.2 if i % 65 == 64 else 0.0 for i in range(sessions)]
    return config, history


def digest(value):
    encoded = json.dumps(value, sort_keys=True, allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def memory():
    try:
        import resource
    except ImportError:
        return {}
    divisor = 1024 if sys.platform == 'darwin' else 1
    return {
        'parent_peak_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / divisor,
        'largest_exited_child_peak_rss_kib': resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / divisor,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples', type=int, default=100)
    parser.add_argument('--sessions', type=int, default=260)
    parser.add_argument('--workers', type=int)
    args = parser.parse_args()
    config, history = fixture(args.sessions)

    fixture_file = io.StringIO(json.dumps(history))
    start = perf_counter()
    history = json.load(fixture_file)
    read_seconds = perf_counter() - start

    request = dict(engine='historical_lots', mode='cohort', data_source='uploaded',
                   config=config, history=history, seed=4511, samples=args.samples,
                   long_count=3, short_count=3)
    if args.workers is not None:
        request['workers'] = args.workers
    preparation = None
    prepared = None
    original_history = studies._history

    def timed_history(*arguments):
        nonlocal preparation, prepared
        start = perf_counter()
        prepared = original_history(*arguments)
        preparation = perf_counter() - start
        return prepared

    with patch.object(studies, '_history', timed_history):
        start = perf_counter()
        result = run_observed_study(request)
        elapsed = perf_counter() - start

    start = perf_counter()
    encoded = json.dumps(result, allow_nan=False).encode()
    serialization = perf_counter() - start
    start = perf_counter()
    exported = study_zip(result)
    export = perf_counter() - start

    digest_fields = (
        'sample_id', 'long_names', 'short_names', 'status', 'after_tax_terminal_wealth',
        'no_harvest_wealth', 'incremental_wealth_vs_benchmark', 'harvesting_benefit',
    )
    financial_rows = [{key: row.get(key) for key in digest_fields} for row in result['rows']]
    ledger = []
    pair_seconds = []
    # Separately time several fixed pairs and verify full trade/annual ledgers.
    tax_fields = ('year', 'payment_date', 'tax', 'loss_used_st', 'loss_used_lt', 'carry_st', 'carry_lt')
    for row in [row for row in result['rows'] if row['status'] == 'completed'][:5]:
        positions = [dict(ticker=ticker, side=side, weight=1)
                     for side, names in [('long', row['long_names']), ('short', row['short_names'])]
                     for ticker in names]
        start = perf_counter()
        for name in ('core_130_30', 'no_harvest'):
            run = simulate_observed(strategy_config(dict(config, positions=positions), name), prepared)
            ledger.append(dict(trades=run['trades'], realizations=run['realizations'],
                               taxes=[{key: annual[key] for key in tax_fields} for annual in run['annual']],
                               wealth=run['summary']['terminal_after_tax_wealth']))
        pair_seconds.append(perf_counter() - start)
    report = dict(samples=args.samples, sessions=args.sessions, workers=args.workers or 1,
                  history_sha256=history_data_sha(history),
                  financial_rows_sha256=digest(financial_rows), sample_ledgers_sha256=digest(ledger),
                  completed=sum(row['status'] == 'completed' for row in result['rows']),
                  local_json_read_seconds=read_seconds, history_alignment_seconds=preparation,
                  cohort_wall_seconds=elapsed,
                  median_pair_seconds=statistics.median(pair_seconds) if pair_seconds else None,
                  json_seconds=serialization, json_bytes=len(encoded), zip_seconds=export,
                  zip_bytes=len(exported), **memory())
    if 'conditional_win_interval' in result:
        report['sampling'] = {key: result[key] for key in (
            'failed_count', 'unique_portfolio_count', 'mean_delta', 'median_delta', 'p05_delta',
            'p95_delta', 'conditional_win_fraction', 'conditional_win_interval',
        )}
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
