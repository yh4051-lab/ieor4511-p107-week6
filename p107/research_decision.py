"""Summarize feasibility and the wealth/risk trade-off on a matched price window."""
from math import sqrt
from statistics import stdev


_LIMITS = {
    'max_drawdown_pct': 'Modeled drawdown',
    'max_gross_exposure_pct': 'Observed gross exposure',
}
_RISK_KEYS = (
    'max_drawdown_pct', 'annualized_volatility_pct', 'max_gross_exposure_pct',
    'max_single_name_gross_weight_pct', 'margin_liquidations',
)


def _client_limits(limits):
    if limits is None:
        return {}
    if not isinstance(limits, dict):
        raise ValueError('Client limits must be an object')
    supported = {*_LIMITS, 'forbid_margin_liquidation'}
    if limits.keys() - supported:
        raise ValueError('Unrecognized client limit')
    active = {}
    for name, label in _LIMITS.items():
        value = limits.get(name)
        if value is None:
            continue
        if type(value) not in (float, int) or not 0 <= value < float('inf'):
            raise ValueError(f'{label} limit must be a finite nonnegative percentage')
        active[name] = value
    if 'forbid_margin_liquidation' in limits:
        value = limits['forbid_margin_liquidation']
        if type(value) is not bool:
            raise ValueError('Margin liquidation limit must be true or false')
        active['forbid_margin_liquidation'] = value
    return active


def _metrics(run, benchmark_days):
    days = run['daily']
    if len(days) != len(benchmark_days) or any(a['date'] != b['date'] for a, b in zip(days, benchmark_days)):
        raise ValueError('Decision comparison requires the same observed sessions for every strategy')
    differences = [
        row['wealth_return'] - base['wealth_return']
        for row, base in zip(days, benchmark_days)
        if row['wealth_return'] is not None and base['wealth_return'] is not None
    ]
    summary = run['summary']
    peak_gross = max(day['gross_pct'] for day in days)
    for event in run['events']:
        if event['event'] == 'margin_liquidation':
            peak_gross = max(peak_gross, 100 * event['trigger_gross'] / event['trigger_equity'])
    return {
        'terminal_after_tax_wealth': summary['terminal_after_tax_wealth'],
        'total_taxes': summary['total_taxes'],
        'net_costs': summary['total_financing_and_fees_net_rebate'],
        'max_drawdown_pct': summary['max_drawdown_pct'],
        'max_gross_exposure_pct': peak_gross,
        'annualized_volatility_pct': summary['annualized_volatility_pct'],
        'tracking_error_pct': 100 * sqrt(252) * stdev(differences) if len(differences) > 1 else None,
        'tracking_error_sessions': len(differences),
        'max_single_name_gross_weight_pct': summary['max_single_name_gross_weight_pct'],
        'margin_liquidations': summary['margin_liquidations'],
    }


def _comparison(run, benchmark, row, base):
    summary, baseline = run['summary'], benchmark['summary']
    contributions = {}
    for key, field, sign in (
        ('initial_cash', 'initial_cash', 1),
        ('outside_proceeds', 'outside_gain_proceeds', 1),
        ('price_pnl', 'cumulative_price_pnl', 1),
        ('net_dividends', 'cumulative_net_dividends', 1),
        ('net_costs', 'total_financing_and_fees_net_rebate', -1),
        ('cash_taxes', 'total_taxes', -1),
    ):
        contributions[key] = sign * (summary[field] - baseline[field])
    leading_component = max(contributions, key=lambda key: abs(contributions[key]))
    wealth_delta = row['terminal_after_tax_wealth'] - base['terminal_after_tax_wealth']
    return {
        'wealth_delta': wealth_delta,
        'contributions': contributions,
        'largest_contribution': leading_component if abs(contributions[leading_component]) >= .01 else None,
        'reconciliation_error': wealth_delta - sum(contributions.values()),
        'risk_delta': {
            key: row[key] - base[key] if row[key] is not None and base[key] is not None else None
            for key in _RISK_KEYS
        },
    }


def summarize_decision(runs, *, exposure_runs=None, limits=None):
    """Rank modeled wealth after applying optional historical risk screens."""
    active_limits = _client_limits(limits)
    candidates = dict(runs)
    if exposure_runs:
        if candidates.keys() & exposure_runs.keys():
            raise ValueError('Each decision candidate needs a unique name')
        candidates.update(exposure_runs)
    benchmark = runs['benchmark']
    days = benchmark['daily']
    rows = []
    for name, run in candidates.items():
        if 'error' in run:
            rows.append(dict(strategy=name, eligibility='unavailable', reasons=[run['error']]))
            continue
        metrics = _metrics(run, days)
        reasons = [
            f'{label} was {metrics[key]:.2f}% and exceeded the {active_limits[key]:g}% limit.'
            for key, label in _LIMITS.items()
            if key in active_limits and metrics[key] > active_limits[key] + 1e-8
        ]
        if active_limits.get('forbid_margin_liquidation') and metrics['margin_liquidations']:
            reasons.append('The account triggered modeled margin liquidation.')
        rows.append(dict(strategy=name, eligibility='excluded' if reasons else 'feasible', reasons=reasons, **metrics))
    base = next(row for row in rows if row['strategy'] == 'benchmark')
    feasible = [row for row in rows if row['eligibility'] == 'feasible']
    highest = max((row['terminal_after_tax_wealth'] for row in feasible), default=0)
    leaders = [
        row for row in feasible
        if highest - row['terminal_after_tax_wealth'] < .01
    ]
    return {
        'window': dict(start=days[0]['date'], end=days[-1]['date'], sessions=len(days)),
        'limits': active_limits,
        'rows': rows,
        'leaders': [row['strategy'] for row in leaders],
        'leader_comparisons': {
            row['strategy']: _comparison(candidates[row['strategy']], benchmark, row, base)
            for row in leaders
        },
        'limitations': [
            'This ranking covers the supplied positions, client assumptions and single price window. '
            'A different portfolio, period, funding cost, tax rate or exit can change the ranking.',
            'Risk is measured at observed closes with outside proceeds removed from daily growth. '
            'Tracking error is the annualized sample deviation of matched wealth returns relative to the Index.',
            'Gross exposure uses closing holdings and includes measured exposure immediately before margin liquidation. '
            'Concentration uses the largest security as a share of gross holdings. The Index position counts as one security.',
            'The screens measure the modeled path and stated client limits. Trading availability, intraday margin, '
            'household wash sales and suitability require additional data.',
        ],
    }
