"""Compare fixed-universe paired cohorts across prespecified periods and pools."""
import argparse
import csv
from datetime import date
import hashlib
import json
from pathlib import Path
from statistics import mean
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from p107.market_data import history_data_sha
from p107.observed_studies import observed_defaults, run_observed_study


def rolling_scenarios(history, window_sessions, step_sessions):
    if window_sessions < 2 or step_sessions < 1:
        raise ValueError('Use a window of at least two sessions and a positive step')
    raw_dates = history.get('dates')
    try:
        dates = [date.fromisoformat(day) for day in raw_dates]
    except (TypeError, ValueError) as error:
        raise ValueError('Price history requires valid ISO session dates') from error
    if (any(day.isoformat() != raw for day, raw in zip(dates, raw_dates))
            or any(a >= b for a, b in zip(dates, dates[1:]))):
        raise ValueError('Price history requires ordered, unique ISO session dates')
    scenarios = []
    for first in range(0, len(dates) - window_sessions + 1, step_sessions):
        start = raw_dates[first]
        end = raw_dates[first + window_sessions - 1]
        scenarios.append(dict(label=f'{start} to {end}', start_date=start, end_date=end))
    if len(scenarios) < 2:
        raise ValueError('The history needs at least two complete windows of the requested size and step')
    return scenarios


def scenario_configs(scenarios, base, long_count, short_count):
    if not isinstance(scenarios, list) or len(scenarios) < 2:
        raise ValueError('Supply at least two scenarios in a JSON array')
    configs = {}
    for scenario in scenarios:
        if not isinstance(scenario, dict):
            raise ValueError('Each scenario must be a JSON object')
        label = scenario.get('label')
        if not isinstance(label, str) or not label.strip() or label in configs:
            raise ValueError('Each scenario requires a unique nonempty label')
        try:
            start, end = (date.fromisoformat(scenario[key]) for key in ('start_date', 'end_date'))
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f'{label} requires valid start_date and end_date') from error
        if start >= end:
            raise ValueError(f'{label} start_date must precede end_date')
        universe = scenario.get('universe', base['universe'])
        if (not isinstance(universe, list)
                or any(ticker not in base['universe'] for ticker in universe)
                or len(universe) != len(set(universe))
                or len(universe) < long_count + short_count):
            raise ValueError(f'{label} universe must include enough unique tickers from the fixed research pool')
        configs[label] = dict(
            base, start_date=start.isoformat(), end_date=end.isoformat(), universe=sorted(universe),
            outside_gain_events=[],
        )
    return configs


def json_write(path, document):
    path.write_text(json.dumps(document, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--history', required=True, type=Path, help='Frozen historical lot-engine snapshot')
    scenarios_or_windows = parser.add_mutually_exclusive_group(required=True)
    scenarios_or_windows.add_argument('--scenarios', type=Path,
                                      help='JSON array with label, start_date, end_date and optional universe')
    scenarios_or_windows.add_argument('--window-sessions', type=int, help='Length of each complete rolling window')
    parser.add_argument('--step-sessions', type=int, help='Distance between starts (defaults to window length)')
    parser.add_argument('--out', required=True, type=Path, help='New private output directory')
    parser.add_argument('--samples', type=int, default=1000)
    parser.add_argument('--seed', type=int, default=4511)
    parser.add_argument('--workers', type=int, default=1)
    parser.add_argument('--long-count', type=int, default=3)
    parser.add_argument('--short-count', type=int, default=3)
    args = parser.parse_args()
    if (not 1 <= args.samples <= 5000 or not 1 <= args.workers <= 4
            or min(args.long_count, args.short_count) < 1):
        parser.error('Use 1–5,000 samples, 1–4 workers and positive long/short counts')
    if args.scenarios is not None and args.step_sessions is not None:
        parser.error('--step-sessions requires --window-sessions')

    history = json.loads(args.history.read_text(encoding='utf-8'))
    rolling = args.window_sessions is not None
    step = args.step_sessions if args.step_sessions is not None else args.window_sessions
    try:
        scenarios = (rolling_scenarios(history, args.window_sessions, step) if rolling
                     else json.loads(args.scenarios.read_text(encoding='utf-8')))
        configs = scenario_configs(scenarios, observed_defaults(), args.long_count, args.short_count)
    except ValueError as error:
        parser.error(str(error))
    snapshot_sha = history_data_sha(history)
    args.out.mkdir(parents=True, exist_ok=False)
    summary = []
    artifacts = []
    shared_manifest_sha = None
    completed_windows = [0] * args.samples
    winning_windows = [0] * args.samples
    for index, (label, config) in enumerate(configs.items(), 1):
        print(f'Running {label}', flush=True)
        result = run_observed_study(dict(
            mode='cohort', engine='historical_lots', data_source='uploaded', history=history,
            config=config, samples=args.samples, seed=args.seed, workers=args.workers,
            long_count=args.long_count, short_count=args.short_count,
        ))
        interval = result['conditional_win_interval'] or {}
        harvesting = [row['harvesting_benefit'] for row in result['rows'] if row['status'] == 'completed']
        prices = result['data_metadata']
        draw_manifest = result['draw_manifest']
        manifest_hash = hashlib.sha256(json.dumps(draw_manifest, sort_keys=True).encode()).hexdigest()
        if rolling:
            if shared_manifest_sha is None:
                shared_manifest_sha = manifest_hash
            if manifest_hash != shared_manifest_sha:
                raise RuntimeError('Rolling windows diverged from the shared draw manifest')
            for row in result['rows']:
                if row['status'] == 'completed':
                    draw_index = row['sample_id'] - 1
                    completed_windows[draw_index] += 1
                    winning_windows[draw_index] += row['incremental_wealth_vs_benchmark'] > 0
        summary.append(dict(
            label=label, data_label=result['data_label'], start_date=prices['actual_start'],
            end_date=prices['actual_end'], sessions=prices['sessions'],
            tickers=' '.join(config['universe']), requested_count=args.samples,
            completed_count=result['completed_count'], failed_count=result['failed_count'],
            unique_portfolio_count=result['unique_portfolio_count'],
            mean_delta=result['mean_delta'], median_delta=result['median_delta'],
            p05_delta=result['p05_delta'], p95_delta=result['p95_delta'],
            mean_paired_harvesting_delta=mean(harvesting) if harvesting else None,
            benchmark_win_fraction=result['benchmark_win_fraction'],
            conditional_win_fraction=result['conditional_win_fraction'],
            conditional_win_lower=interval.get('lower'), conditional_win_upper=interval.get('upper'),
            snapshot_sha256=prices['data_sha256'], draw_manifest_sha256=manifest_hash,
        ))
        # The request already embeds the sliced frozen observations and all
        # effective settings. Keep a separate outcome file for checks after replay.
        request_name = f'{index:02d}_request.json'
        outcome_name = f'{index:02d}_outcomes.json'
        json_write(args.out / request_name, result['request'])
        json_write(args.out / outcome_name, dict(draw_manifest=draw_manifest, rows=result['rows'],
                                                 failure_reasons=result['failure_reasons']))
        artifacts.append(dict(label=label, request=request_name, outcomes=outcome_name,
                              replay_run_id=result['run_id'], metadata=result['metadata']))
    with (args.out / 'summary.csv').open('w', newline='', encoding='utf-8') as output:
        writer = csv.DictWriter(output, fieldnames=summary[0])
        writer.writeheader()
        writer.writerows(summary)
    comparison = dict(
        source_snapshot_sha256=snapshot_sha, seed=args.seed, samples=args.samples, workers=args.workers,
        long_count=args.long_count, short_count=args.short_count, outside_gain_events=[],
        summary=summary, artifacts=artifacts, limits=[
            'The same seed preserves draws between periods with an identical pool. A changed pool changes the draw mapping.',
            'Each draw compares strategies on the same portfolio and observations. The conditional interval describes '
            'sampling within the specified period and pool. It does not predict future performance.',
            'The fixed research universe can have selection and survivorship bias. Point-in-time membership requires a separate dataset.',
        ],
    )
    if rolling:
        windows = len(configs)
        fully_observed_wins = [wins for complete, wins in zip(completed_windows, winning_windows)
                               if complete == windows]
        comparison['rolling_windows'] = dict(
            window_sessions=args.window_sessions, step_sessions=step, complete_windows=windows,
            shared_draw_manifest_sha256=shared_manifest_sha,
            draws_complete_in_every_window=len(fully_observed_wins),
            draws_incomplete_across_windows=args.samples-len(fully_observed_wins),
            draws_ahead_in_every_window=fully_observed_wins.count(windows),
            draws_ahead_in_no_window=fully_observed_wins.count(0),
            draws_ahead_in_some_windows=sum(0 < wins < windows for wins in fully_observed_wins),
        )
        comparison['limits'].append('Rolling windows use the same portfolios. Overlapping windows share observations; '
                                    'counts by win consistency are descriptive.')
    json_write(args.out / 'comparison.json', comparison)
    print(f'Saved {len(summary)} cohort scenarios to {args.out}')


if __name__ == '__main__':
    main()
