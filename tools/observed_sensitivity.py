"""Compare one-factor wealth and risk sensitivities using a frozen snapshot."""
import argparse
import csv
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from p107.market_data import history_data_sha
from p107.observed_engine import PortfolioInfeasible, prepare_observed_history, simulate_observed
from p107.observed_studies import CACHE, annotate_against_index, observed_defaults, strategy_config
from p107.studies import _history


STRATEGIES = ('index', 'long_only_di', 'no_harvest', 'core_130_30')
OUTCOME_FIELDS = {
    'terminal_after_tax_wealth': 'terminal_after_tax_wealth',
    'difference_vs_index': 'incremental_wealth_vs_index',
    'harvested_losses': 'cumulative_harvested_losses',
    'total_taxes': 'total_taxes',
    'net_costs': 'total_financing_and_fees_net_rebate',
    'annualized_volatility_pct': 'annualized_volatility_pct',
    'annualized_tracking_error_pct': 'annualized_tracking_error_pct',
    'max_drawdown_pct': 'max_drawdown_pct',
    'max_single_name_gross_weight_pct': 'max_single_name_gross_weight_pct',
    'margin_liquidations': 'margin_liquidations',
}


def sensitivity_cases(base, dates):
    years = sorted({int(day[:4]) for day in dates})
    full_sale = {'mode': 'full_sale'}
    yield 'reference', 'Reference assumptions', base, full_sale
    for key, values in [('financing_pct', (3, 5, 7)), ('borrow_pct', (.5, 1, 2))]:
        for value in values:
            yield key, value, dict(base, **{key: value}), full_sale

    # The date windows use the same zero outside cash flows. This keeps a
    # calendar year falling outside one window from driving the comparison.
    window_reference = dict(base, outside_gain_events=[])
    yield 'holding_window', 'Full snapshot', window_reference, full_sale
    for count in (3, 5):
        if len(years) <= count:
            continue
        early_end = max(day for day in dates if int(day[:4]) == years[count-1])
        late_start = min(day for day in dates if int(day[:4]) == years[-count])
        yield 'holding_window', f'First {count} calendar years', dict(window_reference, end_date=early_end), full_sale
        yield 'holding_window', f'Last {count} calendar years', dict(window_reference, start_date=late_start), full_sale

    yield 'exit_policy', 'Full sale', base, full_sale
    for count in (3, 4, 5):
        if len(years) >= count:
            yield 'exit_policy', f'{count}-year withdrawal', base, dict(mode='gradual', years=count)
    if len(years) >= 3:
        yield 'exit_policy', '3-year extension reduction', base, dict(mode='extension', years=3)
    yield 'exit_policy', 'Death at horizon', base, dict(mode='death')
    yield 'exit_policy', 'Gift and recipient sale', base, dict(mode='gift')

    for st, lt in ((30, 15), (40, 20), (50, 25)):
        yield 'tax_rates', f'{st}% ST / {lt}% LT', dict(base, tax_st_pct=st, tax_lt_pct=lt), full_sale
    event = base['outside_gain_events'][0]
    for character in ('st', 'lt'):
        for amount in (0, 1_000_000, 3_000_000, 5_000_000):
            config = dict(base, outside_gain_events=[dict(event, amount=amount, character=character)])
            yield 'outside_gain', f'${amount:,} {character.upper()}', config, full_sale
    for year in years:
        if year in (years[0], event['year'], years[-1]):
            config = dict(base, outside_gain_events=[dict(event, year=year)])
            yield 'outside_gain_year', year, config, full_sale

    for long, short in ((130, 30), (150, 50), (200, 100)):
        config = dict(base, long_exposure_pct=long, short_exposure_pct=short)
        yield 'exposure', f'{long}/{short}', config, full_sale


def run_sensitivity(raw, base):
    dates = raw['dates']
    if len(dates) < 2:
        raise ValueError('Supply a snapshot with at least two sessions')
    years = {int(day[:4]) for day in dates}
    event = base['outside_gain_events'][0]
    event_year = event['year'] if event['year'] in years else sorted(years)[len(years)//2]
    base = dict(base, start_date=dates[0], end_date=dates[-1],
                outside_gain_events=[dict(event, year=event_year)])
    symbols = {position['ticker'] for position in base['positions']}
    names = sorted(symbols | {base['substitutes'][symbol]['ticker'] for symbol in symbols} | {base['benchmark']})
    data_label = ('Synthetic fixture' if 'synthetic' in json.dumps(raw['metadata']).lower()
                  else 'Observed price snapshot')
    windows = {}
    cache = {}
    reference_ranks = {}

    def load_window(config):
        key = config['start_date'], config['end_date']
        if key not in windows:
            data = _history(dict(data_source='uploaded', history=raw), config, names, None)
            prepared = prepare_observed_history(data, names)
            windows[key] = data, prepared, history_data_sha(data)
        return windows[key]

    def evaluate(config, policy, data, prepared):
        key = json.dumps([config, policy], sort_keys=True)
        if key in cache:
            return cache[key]
        try:
            run = simulate_observed(config, data, policy, prepared_history=prepared)
        except PortfolioInfeasible as error:
            entry = dict(error=str(error))
        else:
            # Keep the return series required for tracking error. Full position
            # and tax ledgers are not needed in this aggregate CSV.
            entry = dict(summary=run['summary'],
                         daily=[dict(wealth_return=day['wealth_return']) for day in run['daily']])
        cache[key] = entry
        return entry

    for case_id, (parameter, value, config, policy) in enumerate(sensitivity_cases(base, dates), 1):
        data, prepared, snapshot_sha = load_window(config)
        strategy_configs = {name: strategy_config(config, name) for name in STRATEGIES}
        runs = {name: evaluate(effective, policy, data, prepared) for name, effective in strategy_configs.items()}
        wealth = {name: run['summary']['terminal_after_tax_wealth'] for name, run in runs.items()
                  if 'summary' in run}
        ranks = {name: 1 + sum(other > amount + .01 for other in wealth.values())
                 for name, amount in wealth.items()}
        complete = len(ranks) == len(STRATEGIES)
        reference_family = 'holding_window' if parameter == 'holding_window' else 'reference'
        if reference_family not in reference_ranks:
            reference_ranks[reference_family] = ranks if complete else {}
        reference = reference_ranks[reference_family]
        for name, run in runs.items():
            effective = strategy_configs[name]
            outside = next(iter(effective['outside_gain_events']), {})
            rank = ranks.get(name)
            previous_rank = reference.get(name)
            error = run.get('error')
            summary = dict(run.get('summary', {}))
            if 'index' in wealth and rank is not None:
                annotate_against_index(dict(summary=summary, daily=run['daily']), runs['index'])
            exposure = f"{effective['long_exposure_pct']:g}/{effective['short_exposure_pct']:g}"
            strategy_labels = {
                'index': 'Index ETF',
                'long_only_di': 'Long-only harvesting basket',
                'no_harvest': f'{exposure} without harvesting',
                'core_130_30': f'{exposure} with harvesting',
            }
            yield dict(
                case_id=case_id, parameter=parameter, value=value, strategy=name,
                **{key: summary.get(field) for key, field in OUTCOME_FIELDS.items()},
                strategy_label=strategy_labels[name], data_label=data_label,
                snapshot_sha256=snapshot_sha, status='failed' if error else 'completed',
                failure_reason=error, start_date=data['dates'][0], end_date=data['dates'][-1],
                sessions=len(data['dates']), exit_policy=policy['mode'], exit_years=policy.get('years'),
                outside_gain=outside.get('amount', 0), outside_gain_year=outside.get('year'),
                outside_gain_character=outside.get('character'), financing_pct=effective['financing_pct'],
                borrow_pct=effective['borrow_pct'], tax_st_pct=effective['tax_st_pct'],
                tax_lt_pct=effective['tax_lt_pct'], target_long_pct=effective['long_exposure_pct'],
                target_short_pct=effective['short_exposure_pct'], harvest_enabled=effective['harvest_enabled'],
                wealth_rank=rank, rankings_include_all_strategies=complete, reference_rank=previous_rank,
                rank_change=rank-previous_rank if complete and previous_rank is not None else None,
            )


def write_heatmap(rows, out):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import numpy as np

    cases = {}
    for row in rows:
        if row['strategy'] == 'index':
            continue
        label = row['parameter'].replace('_', ' ') + ' · ' + str(row['value'])
        cases.setdefault(row['case_id'], (label, {}))[1][row['strategy']] = row['difference_vs_index']
    candidates = STRATEGIES[1:]
    values = [[results[name] / 1e6 if results[name] is not None else np.nan for name in candidates]
              for _, results in cases.values()]
    maximum = max((abs(value) for line in values for value in line if np.isfinite(value)), default=0.) or 1.
    color = plt.get_cmap('BrBG').copy()
    color.set_bad('#d9d9d9')
    fig, ax = plt.subplots(figsize=(8, max(5, len(values)*.36)))
    heatmap = ax.imshow(np.ma.masked_invalid(values), aspect='auto', cmap=color, vmin=-maximum, vmax=maximum)
    ax.set_yticks(range(len(cases)), [label for label, _ in cases.values()])
    ax.set_xticks(range(len(candidates)), ('Long-only\nbasket', 'Matched\nno harvest', 'Core\nwith harvesting'))
    ax.set_title('Terminal after-tax wealth versus Index ETF')
    ax.set_xlabel(rows[0]['data_label'] + ' · Gray cells indicate an unavailable comparison')
    for y, line in enumerate(values):
        for x, value in enumerate(line):
            finite = np.isfinite(value)
            text = f'{value:+.2f}' if finite else '—'
            ink = 'white' if finite and abs(value) > maximum*.65 else 'black'
            ax.text(x, y, text, ha='center', va='center', color=ink, fontsize=8)
    fig.colorbar(heatmap, ax=ax, label='Core or basket minus Index ETF, USD millions')
    fig.tight_layout()
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=160)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--history', type=Path, help='Frozen snapshot, defaults to the project local cache')
    parser.add_argument('--out', type=Path, help='CSV path, defaults to results_observed or private for custom history')
    parser.add_argument('--heatmap', type=Path, help='Optional PNG, PDF or SVG heatmap path; requires matplotlib')
    args = parser.parse_args()
    out = args.out or ROOT / ('private' if args.history else 'results_observed') / 'sensitivity.csv'
    if args.heatmap and args.heatmap.resolve() == out.resolve():
        parser.error('The CSV and heatmap paths must differ')
    raw = json.loads((args.history or CACHE).read_text(encoding='utf-8'))
    rows = list(run_sensitivity(raw, observed_defaults()))
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open('w', newline='', encoding='utf-8') as output:
        writer = csv.DictWriter(output, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    failed = sum(row['status'] == 'failed' for row in rows)
    print(f'Saved {len(rows)} sensitivity rows to {out} ({failed} infeasible)')
    if args.heatmap:
        write_heatmap(rows, args.heatmap)
        print(f'Saved signed wealth-gap heatmap to {args.heatmap}')


if __name__ == '__main__':
    main()
