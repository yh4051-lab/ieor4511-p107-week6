"""Liquidity funding and common-horizon checks for historical-lot exits."""
import unittest

from p107.observed_engine import simulate_observed
from p107.observed_studies import run_observed_study
from test_observed import flat_case


class LiquidityExitTests(unittest.TestCase):
    def test_proportional_funding_realizes_trades_and_reduces_later_gains(self):
        config, history = flat_case()
        history['prices']['AAA'][-1] = 110
        baseline = simulate_observed(config, history)
        result = simulate_observed(config, history, dict(mode='liquidity', date='2021-01-01', amount=250_000))
        summary = result['summary']
        event = next(event for event in result['events'] if event['event'] == 'liquidity_need')
        self.assertEqual(event['date'], '2021-02-01')
        self.assertAlmostEqual(event['sale_proceeds'], 250_000)
        self.assertAlmostEqual(event['fraction'], .25)
        self.assertEqual(summary['liquidity_status'], 'funded')
        self.assertEqual(summary['liquidity_shortfall'], 0)
        self.assertEqual({trade['side'] for trade in result['trades'] if trade['reason'] == 'liquidity_funding'},
                         {'long', 'short'})
        self.assertAlmostEqual(summary['terminal_after_tax_wealth'], 1_078_000)
        self.assertAlmostEqual(baseline['summary']['terminal_after_tax_wealth']
                               - summary['terminal_after_tax_wealth'], 26_000)
        self.assertLess(summary['max_wealth_identity_error'], 1e-6)

    def test_uses_side_cash_first_and_raises_balance_net_of_fees(self):
        config, history = flat_case()
        config.update(transaction_pct=.25, tax_st_pct=0, tax_lt_pct=0,
                      outside_gain_events=[dict(year=2020, amount=100_000, character='lt')])
        result = simulate_observed(config, history, dict(mode='liquidity', date='2021-02-01', amount=125_000))
        event = next(event for event in result['events'] if event['event'] == 'liquidity_need')
        self.assertEqual(event['existing_side_cash'], 100_000)
        self.assertAlmostEqual(event['sale_proceeds'], 25_000)
        self.assertGreater(event['fee'], 0)
        self.assertAlmostEqual(event['funded'], 125_000)
        self.assertAlmostEqual(result['summary']['terminal_after_tax_wealth'],
                               1_100_000-result['summary']['cost_breakdown']['transactions'])

    def test_shortfall_keeps_remaining_cash_and_does_not_resume_investment(self):
        config, history = flat_case()
        config['rebalance_every_sessions'] = 1
        result = simulate_observed(config, history, dict(mode='liquidity', date='2021-02-01', amount=1_500_000))
        summary = result['summary']
        self.assertEqual(summary['liquidity_status'], 'shortfall')
        self.assertAlmostEqual(summary['liquidity_shortfall'], 500_000)
        self.assertAlmostEqual(summary['terminal_after_tax_wealth'], 1_000_000)
        self.assertAlmostEqual(result['daily'][-1]['debt'], 0)
        self.assertAlmostEqual(result['daily'][-1]['short_collateral'], 0)
        self.assertFalse(any(trade['date'] > '2021-02-01' for trade in result['trades']))

    def test_short_history_study_retains_eligible_exit_policies_and_replays(self):
        config, history = flat_case()
        history['dates'] = history['dates'][:4]
        config['end_date'] = history['dates'][-1]
        for group in ('prices', 'dividends', 'splits'):
            for ticker in history[group]:
                history[group][ticker] = history[group][ticker][:4]
        request = dict(mode='exits', engine='historical_lots', config=config,
                       history=history, data_source='uploaded',
                       liquidity_need=dict(date='2020-02-02', amount=10_000))
        result = run_observed_study(request)
        self.assertEqual(result, run_observed_study(result['request']))
        self.assertEqual(len(result['unavailable_policies']), 4)
        self.assertIn('Hold until death', result['policy_runs'])
        shock = result['policy_runs']['Sudden liquidity need']
        self.assertEqual(set(shock), {'index', 'long_only_di', 'core_130_30'})
        self.assertTrue(all(run['summary']['liquidity_execution_date'] == '2020-02-03'
                            for run in shock.values()))

    def test_gift_can_fund_debt_even_below_the_smallest_proportional_trade(self):
        config, history = flat_case()
        config.update(positions=config['positions'][:1], long_exposure_pct=100, short_exposure_pct=0,
                      manager_pct=8e-11)
        history['prices']['AAA'] = [1000] * len(history['dates'])
        result = simulate_observed(config, history, dict(mode='gift'))
        funding_trade = next(trade for trade in result['trades'] if trade['reason'] == 'gift_funding_sale')
        self.assertGreater(funding_trade['shares'], 1e-8)
        self.assertAlmostEqual(result['daily'][-1]['debt'], 0)

    def test_unaffordable_gift_retains_feasible_strategies_and_other_policies(self):
        config, history = flat_case()
        history['prices']['AAA'][-1] = 110
        history['prices']['CCC'][-1] = 90
        request = dict(mode='exits', engine='historical_lots', config=config, history=history,
                       data_source='uploaded', gift_tax_cost=1_050_000)
        result = run_observed_study(request)
        policies = result['policy_runs']
        gift = policies['Gift with recipient sale']
        self.assertIn('index', policies['Full sale'])
        self.assertIn('core_130_30', gift)
        self.assertNotIn('index', gift)
        unavailable = next(row for row in result['rows']
                           if row['strategy'] == 'index' and row['policy'] == 'Gift with recipient sale')
        self.assertEqual(unavailable['status'], 'unavailable')
        self.assertIn('Negative family wealth', unavailable['failure_reason'])
        self.assertIsNone(gift['core_130_30']['summary']['incremental_wealth_vs_index'])

    def test_estate_cost_applies_after_prior_margin_liquidation(self):
        config, history = flat_case()
        config['maintenance_equity_to_gross_pct'] = 30
        history['prices']['CCC'][1:] = [250] * (len(history['dates']) - 1)
        baseline = simulate_observed(config, history)
        death = simulate_observed(config, history, dict(mode='death', transfer_tax_cost=50_000))
        self.assertEqual(death['summary']['margin_liquidations'], 1)
        self.assertEqual(death['summary']['tax_breakdown']['estate_or_gift_input'], 50_000)
        self.assertAlmostEqual(
            death['summary']['terminal_after_tax_wealth'],
            baseline['summary']['terminal_after_tax_wealth'] - 50_000,
        )
        event = next(event for event in death['events'] if event['event'] == 'death')
        self.assertEqual(event['date'], history['dates'][-1])
        self.assertEqual(event['basis_adjustment'], 0)


if __name__ == '__main__':
    unittest.main()
