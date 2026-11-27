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
    parser.add_argument('--scenarios', required=True, type=Path,
                        help='JSON array with label, start_date, end_date and optional universe for each scenario')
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

    history = json.loads(args.history.read_text(encoding='utf-8'))
    scenarios = json.loads(args.scenarios.read_text(encoding='utf-8'))
    configs = scenario_configs(scenarios, observed_defaults(), args.long_count, args.short_count)
    snapshot_sha = history_data_sha(history)
    args.out.mkdir(parents=True, exist_ok=False)
    summary = []
    artifacts = []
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
    json_write(args.out / 'comparison.json', dict(
        source_snapshot_sha256=snapshot_sha, seed=args.seed, samples=args.samples, workers=args.workers,
        long_count=args.long_count, short_count=args.short_count, outside_gain_events=[],
        summary=summary, artifacts=artifacts, limits=[
            'The same seed preserves draws between periods with an identical pool. A changed pool changes the draw mapping.',
            'Each draw compares strategies on the same portfolio and observations. The conditional interval describes '
            'sampling within the specified period and pool. It does not predict future performance.',
            'The fixed research universe can have selection and survivorship bias. Point-in-time membership requires a separate dataset.',
        ],
    ))
    print(f'Saved {len(summary)} cohort scenarios to {args.out}')


if __name__ == '__main__':
    main()
