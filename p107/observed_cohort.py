"""Deterministic paired sampling over one validated price snapshot."""
from collections import Counter, deque
from concurrent.futures import ProcessPoolExecutor, wait
from math import sqrt
from multiprocessing import get_context
import random
from statistics import mean

from .observed_engine import PortfolioInfeasible, prepare_observed_history, simulate_observed

_WORKER_STATE = None


def _initialize_worker(state):
    global _WORKER_STATE
    _WORKER_STATE = state


def _worker(pair):
    return _simulate_pair(_WORKER_STATE, pair)


def _simulate_pair(state, pair):
    config, prepared, benchmark_wealth = state
    positions = [dict(ticker=ticker, side=side, weight=1)
                 for side, tickers in zip(('long', 'short'), pair) for ticker in tickers]

    def simulate(harvest):
        return simulate_observed(dict(config, positions=positions, harvest_enabled=harvest),
                                 prepared[0], prepared_history=prepared)['summary']

    try:
        h, n = simulate(True), simulate(False)
    except PortfolioInfeasible as error:
        return dict(status='failed', error=str(error), after_tax_terminal_wealth=None,
                    incremental_wealth_vs_benchmark=None, harvesting_benefit=None)
    hw, nw = h['terminal_after_tax_wealth'], n['terminal_after_tax_wealth']
    return dict(status='completed', after_tax_terminal_wealth=hw, no_harvest_wealth=nw,
                incremental_wealth_vs_benchmark=hw-benchmark_wealth, harvesting_benefit=hw-nw,
                harvested_losses=h['cumulative_harvested_losses'], wash_loss_deferred=h['wash_loss_deferred'],
                margin_liquidations=h['margin_liquidations'],
                max_identity_error=max(h['max_wealth_identity_error'], h['max_capital_identity_error']))


def _evaluate(pairs, state, workers, should_cancel):
    # This cache is bound to one effective config, snapshot and engine invocation.
    # A repeated draw is reused even when it appears in the submission window.
    cache = {}
    if workers == 1 or len(pairs) < 2:
        for pair in pairs:
            if should_cancel():
                return
            if pair not in cache:
                cache[pair] = _simulate_pair(state, pair)
            yield cache[pair]
        return

    pool = ProcessPoolExecutor(max_workers=min(workers, len(pairs)), mp_context=get_context('spawn'),
                               initializer=_initialize_worker, initargs=(state,))
    pending = deque()
    remaining = iter(pairs)
    try:
        def submit(pair):
            if pair not in cache:
                cache[pair] = pool.submit(_worker, pair)
            pending.append(cache[pair])

        for _ in range(min(workers * 2, len(pairs))):
            if should_cancel():
                return
            submit(next(remaining))
        while pending and not should_cancel():
            # Consume in manifest order, so a partial run has a replayable prefix.
            future = pending[0]
            if not wait((future,), timeout=.2).done:
                continue
            pending.popleft()
            yield future.result()
            next_pair = next(remaining, None)
            if next_pair is not None and not should_cancel():
                submit(next_pair)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def _quantile(values, probability):
    if not values:
        return None
    index = (len(values)-1)*probability
    lower = int(index)
    fraction = index-lower
    return values[lower]*(1-fraction)+values[min(lower+1, len(values)-1)]*fraction


def _wilson_interval(wins, count):
    if not count:
        return None
    z = 1.959963984540054
    fraction = wins/count
    denominator = 1+z*z/count
    center = (fraction+z*z/(2*count))/denominator
    radius = z*sqrt((fraction*(1-fraction)+z*z/(4*count))/count)/denominator
    return dict(lower=max(0., center-radius), upper=min(1., center+radius), confidence=.95)


def evaluate_cohort(request, config, data, originals, benchmark_config, *,
                    should_cancel, report_progress):
    draws = request.get('samples', 100)
    seed = request.get('seed', 4511)
    long_count = request.get('long_count', 3)
    short_count = request.get('short_count', 3)
    workers = request.get('workers', 1)
    limit = request.get('cohort_replay_count', draws)
    if (any(type(x) is not int for x in (draws, seed, long_count, short_count, workers, limit))
            or not 1 <= draws <= 5000 or not 1 <= workers <= 4 or not 0 <= limit <= draws
            or min(long_count, short_count) < 1 or long_count+short_count > len(originals)):
        raise ValueError('Use 1–5,000 samples, 1–4 workers and valid long/short counts')
    if config.get('universe_kind') != 'fixed_research_universe':
        raise ValueError('Observed random mode requires an explicitly labeled fixed research universe')
    rng = random.Random(seed)
    universe = sorted(originals)
    pairs = []
    manifest = []
    for sample_id in range(1, draws+1):
        names = rng.sample(universe, long_count+short_count)
        long_names, short_names = sorted(names[:long_count]), sorted(names[long_count:])
        pairs.append((tuple(long_names), tuple(short_names)))
        manifest.append(dict(sample_id=sample_id, long_names=long_names, short_names=short_names))

    rows, convergence, deltas = [], [], []
    failures = Counter()
    wins = 0
    total_delta = 0.
    if limit and not should_cancel():
        prepared = prepare_observed_history(data, data['prices'])
        benchmark = simulate_observed(benchmark_config, data, prepared_history=prepared)
        benchmark_wealth = benchmark['summary']['terminal_after_tax_wealth']
        state = config, prepared, benchmark_wealth
        interval = max(1, draws//50)
        for i, evaluation in enumerate(_evaluate(pairs[:limit], state, workers, should_cancel), 1):
            row = dict(**manifest[i-1], seed=seed, benchmark_wealth=benchmark_wealth, **evaluation)
            rows.append(row)
            if row['status'] == 'completed':
                delta = row['incremental_wealth_vs_benchmark']
                deltas.append(delta)
                wins += delta > 0
                total_delta += delta
            else:
                failures[row['error']] += 1
            if i == 1 or i % interval == 0:
                convergence.append(_convergence(i, len(deltas), total_delta, wins))
            report_progress(i, len(deltas), i-len(deltas))

    processed, completed = len(rows), len(deltas)
    if processed and convergence[-1]['processed_count'] != processed:
        convergence.append(_convergence(processed, completed, total_delta, wins))
    ordered = sorted(deltas)
    return dict(rows=rows, draws=draws, seed=seed, formation_date=config['start_date'],
                completed_count=completed, processed_count=processed, failed_count=processed-completed,
                unique_portfolio_count=len(set(pairs[:processed])), cancelled=processed < draws,
                draw_manifest=manifest, benchmark_win_fraction=wins/processed if processed else None,
                conditional_win_fraction=wins/completed if completed else None,
                conditional_win_interval=_wilson_interval(wins, completed),
                mean_delta=mean(deltas) if completed else None, p05_delta=_quantile(ordered, .05),
                median_delta=_quantile(ordered, .5), p95_delta=_quantile(ordered, .95),
                convergence=convergence, failure_reasons=[dict(reason=reason, count=count)
                                                        for reason, count in failures.items()])


def _convergence(processed, completed, total_delta, wins):
    return dict(processed_count=processed, completed_count=completed,
                mean_delta=total_delta/completed if completed else None,
                conditional_win_fraction=wins/completed if completed else None)
