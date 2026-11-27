"""Four employer questions on the same observed-price, tax-lot engine."""
from copy import deepcopy
import hashlib
import json
from math import sqrt
from pathlib import Path
from statistics import stdev

from .observed_engine import PortfolioInfeasible, simulate_observed
from .observed_cohort import evaluate_cohort
from .market_data import history_data_sha, load_history
from .research_decision import client_limits, summarize_decision

ROOT=Path(__file__).resolve().parents[1]
CACHE=ROOT/'data/raw/observed_2019_2025.json'


def observed_defaults():
    c=json.loads((ROOT/'configs/observed_study.json').read_text(encoding='utf-8'))
    c['substitutes']={t:dict(ticker=s,reviewed_not_substantially_identical=True,
                             review_basis='Explicit different-issuer research assumption; not legal approval')
                       for t,s in zip(c['universe'],c['replacement_tickers'])}
    return c


def strategy_config(config,name):
    c=deepcopy(config)
    if name=='index':
        c.update(positions=[dict(ticker=c.get('benchmark','SPY'),side='long',weight=1)],
                 long_exposure_pct=100,short_exposure_pct=0,harvest_enabled=False,
                 manager_pct=c.get('benchmark_manager_pct',0),rebalance_every_sessions=100000)
    elif name=='long_only_di':
        c['positions']=[dict(ticker=p['ticker'],side='long',weight=1) for p in c['positions']]
        c.update(long_exposure_pct=100,short_exposure_pct=0,harvest_enabled=True,
                 manager_pct=c.get('di_manager_pct',.25))
    elif name=='no_harvest':c['harvest_enabled']=False
    elif name=='core_130_30':c['harvest_enabled']=True
    else:raise ValueError('Unknown strategy')
    return c


def comparison(config,data,policy=None,include_no_harvest=False,*,retain_economic_failures=False):
    names=['index','long_only_di','core_130_30']+(['no_harvest'] if include_no_harvest else [])
    runs = {}
    for name in names:
        try:
            runs[name] = simulate_observed(strategy_config(config,name), data, policy)
        except PortfolioInfeasible as error:
            if not retain_economic_failures:
                raise
            runs[name] = {'error': str(error)}
    benchmark = None if 'error' in runs['index'] else runs['index']
    for run in runs.values():
        if 'error' not in run:
            annotate_against_index(run, benchmark)
    return runs


def annotate_against_index(run, benchmark):
    summary = run['summary']
    delta = None
    excess = []
    if benchmark is not None:
        delta = summary['terminal_after_tax_wealth']-benchmark['summary']['terminal_after_tax_wealth']
        excess = [day['wealth_return']-index_day['wealth_return']
                  for day, index_day in zip(run['daily'], benchmark['daily'], strict=True)
                  if day['wealth_return'] is not None and index_day['wealth_return'] is not None]
    summary.update(
        incremental_wealth_vs_index=delta,
        incremental_wealth_vs_benchmark=delta,
        cumulative_total_tax=summary['total_taxes'],
        cumulative_net_costs=summary['total_financing_and_fees_net_rebate'],
        annualized_tracking_error_pct=100*sqrt(252)*stdev(excess) if len(excess)>1 else None,
    )


def compare_exposure_targets(config, data, runs, policy=None):
    """Keep the same securities, costs and dates while changing exposure targets."""
    long_pct = float(config.get('long_exposure_pct', 130))
    short_pct = float(config.get('short_exposure_pct', 30))
    label = f'{long_pct:g}/{short_pct:g}'
    candidates = [
        ('Index ETF', 100, 0, runs['index']),
        ('Long-only harvesting basket', 100, 0, runs['long_only_di']),
        (f'{label} without harvesting', long_pct, short_pct, runs['no_harvest']),
        (f'{label} with harvesting', long_pct, short_pct, runs['core_130_30']),
    ]
    rows = []
    for name, long, short, run in candidates:
        row = dict(label=name, target_long_pct=long, target_short_pct=short)
        if 'error' in run:
            row.update(status='unavailable', failure_reason=run['error'])
        else:
            row.update(status='completed', failure_reason=None, **run['summary'])
        rows.append(row)
    exposure_runs = {}
    benchmark = None if 'error' in runs['index'] else runs['index']
    has_short_book = any(position['side'] == 'short' for position in config['positions'])
    for long, short in ((130, 30), (150, 50), (200, 100)):
        if (long, short) == (long_pct, short_pct):
            continue
        row = dict(label=f'{long}/{short} with harvesting', target_long_pct=long, target_short_pct=short,
                   status='completed', failure_reason=None)
        if not has_short_book:
            reason = 'This exposure preset requires a short position in the supplied portfolio.'
            row.update(status='unavailable', failure_reason=reason)
            exposure_runs[row['label']] = {'error': reason}
            rows.append(row)
            continue
        variant = strategy_config(config, 'core_130_30')
        variant.update(long_exposure_pct=long, short_exposure_pct=short)
        try:
            run = simulate_observed(variant, data, policy)
        except PortfolioInfeasible as error:
            row.update(status='failed', failure_reason=str(error))
            exposure_runs[row['label']] = {'error': str(error)}
        else:
            annotate_against_index(run, benchmark)
            row.update(run['summary'])
            exposure_runs[row['label']] = run
        rows.append(row)
    return rows, exposure_runs


def zero_gain_attribution(runs):
    """Reconcile signed cash contributions and explain both benchmark gaps."""
    cash_rows = {}
    diagnostics = {}
    for name, run in runs.items():
        s = run['summary']
        a = run['cash_attribution']
        costs = s['cost_breakdown']
        final_tax = a['final_capital_settlement']
        cash_rows[name] = {
            'initial_cash': s['initial_cash'],
            'outside_gain_proceeds': s['outside_gain_proceeds'],
            **{key: a[key] for key in ('long_price_pnl', 'short_price_pnl', 'long_dividends', 'short_dividends')},
            **{key: -costs.get(key, 0) for key in ('financing', 'borrow', 'management', 'advisor', 'transactions', 'rebate')},
            'prior_capital_tax': -(s['total_capital_taxes']-final_tax),
            'final_capital_settlement': -final_tax,
            'other_taxes': -(s['total_taxes']-s['total_capital_taxes']),
        }
        final = run['daily'][-1]
        diagnostics[name] = {
            'terminal_after_tax_wealth': s['terminal_after_tax_wealth'],
            'reconciliation_error': s['terminal_after_tax_wealth']-sum(cash_rows[name].values()),
            'max_daily_wealth_error': s['max_wealth_identity_error'],
            'max_daily_price_pnl_error': s['max_capital_identity_error'],
            **{key: final[key] for key in ('long_mv', 'short_mv', 'free_cash', 'short_collateral', 'debt', 'investor_side_cash')},
            **{key: s[key] for key in ('cumulative_harvested_losses', 'remaining_carry_st', 'remaining_carry_lt')},
            **{key: sum(row[key] for row in run['annual']) for key in
               ('realized_st_gain', 'realized_lt_gain', 'loss_used_st', 'loss_used_lt', 'tax_offset_from_losses')},
        }

    rows = [dict(component=key, **{name: parts[key] for name, parts in cash_rows.items()})
            for key in cash_rows['core_130_30']]
    for row in rows:
        row['vs_index'] = row['core_130_30']-row['index']
        row['vs_no_harvest'] = row['core_130_30']-row['no_harvest']
    return dict(rows=rows, diagnostics=diagnostics, exit_policy='full_sale',
                annual=[dict(strategy=name, **row) for name, run in runs.items() for row in run['annual']],
                terminal_deltas={name: diagnostics['core_130_30']['terminal_after_tax_wealth']
                                 - diagnostics[name]['terminal_after_tax_wealth']
                                 for name in ('index', 'long_only_di', 'no_harvest')})


def search_crossings(evaluate,maximum=5000000.,step=250000.):
    """Refine bracketed signs to a cent of wealth without bridging failed runs."""
    from math import isfinite

    if not 0 < step <= maximum <= 100000000:
        raise ValueError('Invalid break-even search range')
    if maximum / step > 1000:
        raise ValueError('Search grid is too large')
    tolerance = .01
    failures = []

    def sample(amount):
        delta = evaluate(amount)
        if delta is None or not isfinite(delta):
            failures.append(amount)
            return None
        return delta

    amounts = [i * step for i in range(int(maximum / step) + 1) if i * step < maximum]
    amounts.append(maximum)
    points = [(amount, sample(amount)) for amount in amounts]
    valid_deltas = [delta for _, delta in points if delta is not None]
    tied = len(valid_deltas) == len(points) and all(abs(delta) < tolerance for delta in valid_deltas)
    roots = [] if tied else [(amount, delta) for amount, delta in points
                             if delta is not None and abs(delta) < tolerance]
    unresolved = []
    for (lo, a), (hi, b) in zip(points, points[1:]):
        if a is None or b is None or a*b >= 0 or min(abs(a), abs(b)) < tolerance:
            continue
        for _ in range(40):
            mid = (lo + hi) / 2
            value = sample(mid)
            if value is None:
                unresolved.append(dict(lower_usd=lo, upper_usd=hi, reason='failed_evaluation'))
                break
            if abs(value) < tolerance:
                roots.append((mid, value))
                break
            if a * value < 0:
                hi = mid
            else:
                lo, a = mid, value
        else:
            unresolved.append(dict(lower_usd=lo, upper_usd=hi, reason='no_cent_residual'))

    if failures:
        reason = 'incomplete'
    elif unresolved:
        reason = 'unresolved_sign_change'
    elif roots:
        reason = 'root_found'
    elif tied:
        reason = 'tied_at_all_grid_points'
    elif all(delta > 0 for delta in valid_deltas):
        reason = 'all_sampled_ahead'
    else:
        reason = 'all_sampled_behind'
    roots.sort()
    status = 'crossing_found' if roots else 'incomplete' if failures or unresolved else 'no_crossing_in_range'
    return dict(status=status,reason=reason,failed_amounts_usd=sorted(set(failures)),
                unresolved_brackets=unresolved,
                roots_usd=[x for x,_ in roots],residuals_usd=[y for _,y in roots],
                minimum_usd=0,maximum_usd=maximum,grid_step_usd=step,
                curve=[dict(gain=x,delta=y) for x,y in points],
                limitation='The finite grid can miss tangencies and narrow crossings. A sign change only yields a threshold when the residual is within one cent of wealth.')


def run_observed_study(request,history_provider=None,progress=None,*,should_cancel=None,cohort_progress=None):
    from .studies import _history
    req=deepcopy(request);c=deepcopy(req['config']);mode=req['mode']
    source=req.get('data_source','local_cache')
    if source=='local_cache':
        if not CACHE.exists():raise ValueError('Download the local observed dataset with python tools/fetch_market_study.py, or choose Fetch historical prices.')
        req['history']=json.loads(CACHE.read_text(encoding='utf-8'));req['data_source']='uploaded'
    originals=(c.get('universe',[]) if mode=='cohort' else [p['ticker'] for p in c['positions']])
    if not originals or len(set(originals))!=len(originals):raise ValueError('Supply a nonempty unique research universe')
    subs=c.get('substitutes',{})
    if any(t not in subs for t in originals):raise ValueError('Every research stock needs an explicit replacement')
    names=sorted(set(originals+[subs[t]['ticker'] for t in originals]))
    benchmark=c.get('benchmark','SPY');names=[n for n in names if n!=benchmark]+[benchmark]
    data=_history(req,c,names,history_provider or load_history)
    data['metadata']['data_sha256']=history_data_sha(data)
    req.update(engine='historical_lots',history=data,data_source='uploaded')
    result=dict(mode=mode,engine='historical_lots',data_metadata=data['metadata'])
    warnings=[
        'Observed prices; hypothetical trades. This is not manager performance or an actual client tax return.',
        'FIFO lots match same-ticker long purchases and short openings within 30 days before/after losses, including ordinary rebalances and substitute sales. Quantities, deferred losses and replacement basis are recorded.',
        'The research account has no household/IRA/options activity, no simultaneous long/short position in the same security, and no trades for 30 days after final liquidation. Cross-account matching and corporate-relationship determinations require additional data.',
        'Different-issuer substitutes are explicit research assumptions. They preserve invested notional, not identical market or factor exposure.',
        'Prior-close harvest signals execute next close. Scheduled close rebalancing assumes execution at the observed close; bid/ask spreads, market impact and borrow recalls are not observed.',
        'Annual capital tax is paid on the first observed session on/after February 1 of the following year so the December wash window can finish. All outstanding taxes settle at the horizon. This is a timing convention, not the actual estimated-tax calendar.',
        'Outside events enter investor cash at calendar year-end; incremental proceeds equal taxable gain. Client proceeds and original outside basis are separate missing inputs.',
        'Costs, flat tax rates, borrow availability and the maintenance threshold are assumptions. A daily-close maintenance breach liquidates the account; intraday margin and gap execution are not modeled.',
        'SPY observed prices already reflect fund expenses; benchmark manager fee is only an additional entered fee. Long-only DI is an equal-weight harvesting basket of the same selected names, not a calibrated index-tracking product.',
        'Positive dividends use the entered dividend rate; short payments in lieu reduce cash. Ordinary stock short positions closed within 45 days add those payments to closing basis; itemized interest deductions and extraordinary distributions require client review.'
    ]
    if mode=='historical':
        limits = client_limits(req.get('client_limits'))
        strategy_names = {'harvest': 'core_130_30', 'no_harvest': 'no_harvest',
                          'benchmark': 'index', 'long_only_di': 'long_only_di'}
        runs=comparison(c,data,include_no_harvest=True,retain_economic_failures=True)
        if 'error' in runs['index']:
            raise PortfolioInfeasible('Index comparison unavailable: '+runs['index']['error'])
        result['results'] = {label: runs[name] for label, name in strategy_names.items()}
        result['rows'] = [
            dict(strategy=name,status='unavailable',failure_reason=run['error'])
            if 'error' in run else dict(strategy=name,status='completed',**run['summary'])
            for name,run in result['results'].items()
        ]
        harvest = runs['core_130_30'].get('summary')
        control = runs['no_harvest'].get('summary')
        result['harvesting_benefit'] = (
            harvest['terminal_after_tax_wealth']-control['terminal_after_tax_wealth']
            if harvest is not None and control is not None else None
        )
        extra_runs = {}
        if req.get('compare_exposures') is True:
            result['exposure_comparison'], extra_runs = compare_exposure_targets(c,data,runs)
            warnings.append('Exposure comparisons reuse the selected positions, price snapshot, dates and cost assumptions. Tracking error measures the dispersion of modeled wealth returns relative to the Index strategy.')
        liquidity_runs = None
        if need := limits.get('liquidity_need'):
            liquidity_policy = dict(mode='liquidity', **need)
            funded = comparison(c, data, liquidity_policy, include_no_harvest=True,
                                retain_economic_failures=True)
            liquidity_runs = {label: funded[name] for label, name in strategy_names.items()}
            if extra_runs:
                _, funded_variants = compare_exposure_targets(c, data, funded, liquidity_policy)
                liquidity_runs.update(funded_variants)
        result['decision'] = summarize_decision(result['results'], exposure_runs=extra_runs,
                                                limits=limits, liquidity_runs=liquidity_runs)
    elif mode=='exits':
        policies=[('Full sale',dict(mode='full_sale'))]
        policies += [(f'{n}-year full-portfolio exit',dict(mode='gradual',years=n)) for n in (3,4,5)]
        policies += [('3-year extension reduction + final sale',dict(mode='extension',years=3)),
                     ('Hold until death',dict(mode='death',transfer_tax_cost=req.get('estate_tax_cost',0))),
                     ('Gift with recipient sale',dict(mode='gift',recipient_tax_st_pct=req.get('recipient_tax_st_pct',40),
                          recipient_tax_lt_pct=req.get('recipient_tax_lt_pct',20),transfer_tax_cost=req.get('gift_tax_cost',0)))]
        liquidity = req.get('liquidity_need')
        if liquidity is not None:
            if not isinstance(liquidity, dict):
                raise ValueError('Liquidity need requires a date and amount')
            policies.append(('Sudden liquidity need', dict(mode='liquidity', date=liquidity.get('date'),
                                                          amount=liquidity.get('amount'))))
        rows=[];annual=[];policy_runs={};base={}
        calendar_years = len({day[:4] for day in data['dates']})
        unavailable = []
        for label,policy in policies:
            if policy.get('years', 0) > calendar_years:
                unavailable.append(dict(policy=label, reason=f"Requires at least {policy['years']} observed calendar years."))
                continue
            if progress:progress('Exit: '+label)
            runs=comparison(c,data,policy,retain_economic_failures=True)
            policy_runs[label]={name:run for name,run in runs.items() if 'error' not in run}
            for name,run in runs.items():
                if 'error' in run:
                    rows.append(dict(policy=label,strategy=name,status='unavailable',failure_reason=run['error'],
                                     terminal_after_tax_wealth=None,difference_vs_full_sale=None,
                                     incremental_wealth_vs_index=None))
                    continue
                s=run['summary']
                if label=='Full sale':base[name]=s['terminal_after_tax_wealth']
                difference = s['terminal_after_tax_wealth']-base[name] if name in base else None
                rows.append(dict(policy=label,strategy=name,status='completed',**s,difference_vs_full_sale=difference))
                annual.extend(dict(policy=label,strategy=name,**r) for r in run['annual'])
        result.update(rows=rows,annual=annual,policy_runs=policy_runs,unavailable_policies=unavailable)
        warnings += ['All exit policies use the same historical prices and actual modeled tax lots. Gradual sales withdraw a fraction at the last session of each of the last 3/4/5 calendar years; remaining assets stay invested.',
                     'Terminal wealth includes all remaining cash at the same final date after modeled settlement. Withdrawn proceeds remain in investor cash at zero interest and are available to pay modeled taxes.',
                     'Death occurs at the horizon: close shorts in the donor account, adjust eligible long shares individually to FMV, then sell. No automatic adjustment of short liabilities. The assumed ordinary eligible property excludes inheritance exceptions.',
                     'Gift occurs at the horizon: close shorts and fund donor debt/taxes before transferring unencumbered long shares. Recipient sale uses each lot\'s carryover gain basis / gift-date FMV loss basis. Donor carryforwards stay with the donor. Wealth is combined family wealth.',
                     'Estate and gift taxes are explicit optional dollar costs, default zero because household estate, exemptions and transfer history are unavailable. The engine does not determine those taxes.']
        if liquidity is not None:
            warnings.append('A liquidity need executes at the first observed close on or after the requested date. Existing investor cash funds the need first, then proportional reductions of the long and short books raise the remainder net of fees. Funding is measured before subsequent tax settlements. Any shortfall is reported.')
    elif mode=='one_time':
        year = int(req.get('event_year', c.get('event_year', 2021)))
        character = req.get('character', 'st')
        if character not in ('st', 'lt'):
            raise ValueError('Choose ST or LT')
        compare_year = int(req['compare_year']) if req.get('compare_year') is not None else year
        available_years = {int(day[:4]) for day in data['dates']}
        if any(y not in available_years for y in (year, compare_year)):
            raise ValueError('Outside gain years must have observed sessions')
        compare_characters = req.get('compare_characters', False)
        if type(compare_characters) is not bool:
            raise ValueError('compare_characters must be boolean')
        expected_outcomes = (0., 1e6, 3e6, 5e6)
        main_strategies = ('index', 'long_only_di', 'core_130_30')
        memo = {}
        failures = []

        def evaluate(amount, event_year=year, tax_character=character):
            # Zero proceeds produce the same trades regardless of event timing
            # or character. Use the primary zero run for each comparison.
            primary_zero = amount == 0
            key = (amount, year, character) if primary_zero else (amount, event_year, tax_character)
            if key in memo:
                return memo[key]
            scenario = dict(c, outside_gain_events=[dict(year=key[1], amount=amount, character=key[2])])
            names = (*main_strategies, 'no_harvest') if primary_zero else main_strategies
            strategy_configs = {name: strategy_config(scenario, name) for name in names}
            audit_runs, summaries = {}, {}
            for name, config in strategy_configs.items():
                try:
                    run = simulate_observed(config, data)
                except PortfolioInfeasible as error:
                    message = str(error)
                    summaries[name] = dict(status='failed', error=message, terminal_after_tax_wealth=None)
                    failures.append(dict(outside_gain=amount, event_year=key[1], character=key[2],
                                         strategy=name, error=message))
                    continue
                if primary_zero:
                    audit_runs[name] = run
                summary = dict(run['summary'], status='completed')
                summary.update(cumulative_total_tax=summary['total_taxes'],
                               cumulative_net_costs=summary['total_financing_and_fees_net_rebate'])
                for field in ('loss_used_st', 'loss_used_lt', 'tax_offset_from_losses'):
                    summary['cumulative_' + field] = sum(row[field] for row in run['annual'])
                summaries[name] = summary
            index_wealth = summaries['index']['terminal_after_tax_wealth']
            for summary in summaries.values():
                wealth = summary['terminal_after_tax_wealth']
                delta = wealth - index_wealth if wealth is not None and index_wealth is not None else None
                summary.update(incremental_wealth_vs_index=delta, incremental_wealth_vs_benchmark=delta)
            if primary_zero and len(audit_runs) == len(names):
                result['zero_gain_audit'] = zero_gain_attribution(audit_runs)
                result['zero_gain_audit']['strategy_configs'] = strategy_configs
            if progress:
                progress(f'Outside gain: ${amount:,.0f} ({event_year}, {tax_character.upper()})')
            memo[key] = summaries
            return summaries

        def fixed_rows(event_year, tax_character, include_control=False):
            return [dict(outside_gain=amount, event_year=event_year, character=tax_character, strategy=name, **s)
                    for amount in expected_outcomes for name, s in evaluate(amount, event_year, tax_character).items()
                    if include_control or name != 'no_harvest']

        rows = fixed_rows(year, character, include_control=True)
        alternate_years = sorted({year, compare_year})
        alternate_characters = ('st', 'lt') if compare_characters else (character,)
        comparison_rows = [row for y in alternate_years for char in alternate_characters
                           if (y, char) != (year, character) for row in fixed_rows(y, char)]
        searches, gap_changes = [], []
        for comparator in ('index','long_only_di'):
            def delta(amount):
                runs = evaluate(amount)
                core = runs['core_130_30']['terminal_after_tax_wealth']
                benchmark = runs[comparator]['terminal_after_tax_wealth']
                return core - benchmark if core is not None and benchmark is not None else None

            searches.append(dict(comparator=comparator,event_year=year,character=character,
                                 **search_crossings(delta,float(req.get('search_max',5e6)),float(req.get('search_step',250000)))))
            for low, high in zip(expected_outcomes, expected_outcomes[1:]):
                low_gap, high_gap = delta(low), delta(high)
                change = dict(comparator=comparator, from_gain=low, to_gain=high,
                              gap_change=None, price_and_dividend_change=None,
                              cost_contribution_change=None, tax_contribution_change=None)
                if low_gap is not None and high_gap is not None:
                    before, after = evaluate(low), evaluate(high)

                    def contribution(field):
                        return ((after['core_130_30'][field] - after[comparator][field])
                                - (before['core_130_30'][field] - before[comparator][field]))

                    change.update(gap_change=high_gap-low_gap,
                                  price_and_dividend_change=contribution('cumulative_price_pnl')
                                      + contribution('cumulative_net_dividends'),
                                  cost_contribution_change=-contribution('cumulative_net_costs'),
                                  tax_contribution_change=-contribution('cumulative_total_tax'))
                gap_changes.append(change)
        result.update(rows=rows,searches=searches,comparison_rows=comparison_rows,
                      scenario_failures=failures,gain_gap_changes=gap_changes)
    elif mode=='cohort':
        def report_progress(processed, completed, failed):
            if progress:
                progress(f'Portfolio {processed}/{req.get("samples", 100)}: {completed} completed, {failed} failed')
            if cohort_progress:
                cohort_progress(processed, completed, failed)

        result.update(evaluate_cohort(
            req, c, data, originals, strategy_config(c,'index'),
            should_cancel=should_cancel or (lambda: False), report_progress=report_progress,
        ))
        if result['cancelled']:
            req['cohort_replay_count']=result['processed_count']
        warnings += [c.get('universe_note','Fixed research universe, not historical index membership.'),
                     'Quantiles use completed draws. The all-attempted win fraction counts failures as zero wins. '
                     'The Wilson interval is conditional on completed draws under this fixed historical design. '
                     'It reflects sampling variability and does not account for market, period, or universe uncertainty.']
    else:raise ValueError('Unknown observed study')
    synthetic='synthetic' in json.dumps(data['metadata']).lower()
    result.update(data_label='SYNTHETIC TEST of historical lot engine' if synthetic else 'Observed market prices · hypothetical strategy',warnings=warnings,request=req)
    hashes={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted((ROOT/'p107').glob('*.py'))}
    result['metadata']=dict(source_sha256=hashes,request_sha256=hashlib.sha256(json.dumps(req,sort_keys=True,allow_nan=False).encode()).hexdigest())
    result['run_id']=hashlib.sha256(json.dumps(result,sort_keys=True,allow_nan=False).encode()).hexdigest()[:20]
    return result
