"""Matched wealth, risk and eligibility checks for the decision summary."""
import unittest
from copy import deepcopy

from p107.observed_engine import simulate_observed
from p107.observed_studies import run_observed_study, strategy_config
from p107.research_decision import summarize_decision
from test_observed import flat_case


class ResearchDecisionTests(unittest.TestCase):
    def setUp(self):
        config, data = flat_case()
        data['prices']['AAA'][-1] = 110
        data['prices']['CCC'][-1] = 90
        self.runs = {
            'harvest': simulate_observed(strategy_config(config, 'core_130_30'), data),
            'benchmark': simulate_observed(strategy_config(config, 'index'), data),
        }

    def test_wealth_gap_explains_gains_and_cash_taxes_with_risk(self):
        decision = summarize_decision(self.runs)
        self.assertEqual(decision['leaders'], ['harvest'])
        comparison = decision['leader_comparisons']['harvest']
        self.assertEqual(comparison['largest_contribution'], 'price_pnl')
        self.assertAlmostEqual(comparison['contributions']['price_pnl'], 160_000)
        self.assertAlmostEqual(comparison['contributions']['cash_taxes'], -38_000)
        self.assertAlmostEqual(comparison['wealth_delta'], 122_000)
        self.assertAlmostEqual(comparison['reconciliation_error'], 0)
        self.assertAlmostEqual(comparison['risk_delta']['max_gross_exposure_pct'], 60)
        rows = {row['strategy']: row for row in decision['rows']}
        self.assertGreater(rows['harvest']['tracking_error_pct'], 0)
        self.assertEqual(rows['benchmark']['tracking_error_pct'], 0)
        self.assertEqual(decision['window']['sessions'], len(self.runs['benchmark']['daily']))

    def test_client_limits_can_change_leader_and_preserve_unavailable_candidate(self):
        decision = summarize_decision(
            self.runs, limits={'max_gross_exposure_pct': 125},
            exposure_runs={'200/100 with harvesting': {'error': 'Insolvent margin liquidation'}},
        )
        self.assertEqual(decision['leaders'], ['benchmark'])
        rows = {row['strategy']: row for row in decision['rows']}
        self.assertEqual(rows['harvest']['eligibility'], 'excluded')
        self.assertIn('125%', rows['harvest']['reasons'][0])
        self.assertEqual(rows['200/100 with harvesting']['eligibility'], 'unavailable')
        self.assertIsNone(decision['leader_comparisons']['benchmark']['largest_contribution'])
        decision = summarize_decision(self.runs, limits={'max_gross_exposure_pct': 0})
        self.assertEqual(decision['leaders'], [])

    def test_client_margin_and_drawdown_limits_screen_distinct_risks(self):
        runs = deepcopy(self.runs)
        runs['harvest']['summary'].update(margin_liquidations=1, max_drawdown_pct=25)
        decision = summarize_decision(
            runs, limits={'max_drawdown_pct': 20, 'forbid_margin_liquidation': True},
        )
        row = next(row for row in decision['rows'] if row['strategy'] == 'harvest')
        self.assertEqual(len(row['reasons']), 2)
        self.assertEqual(decision['leaders'], ['benchmark'])

    def test_concentration_cap_counts_index_as_one_security(self):
        decision = summarize_decision(self.runs, limits={'max_single_name_gross_weight_pct': 90})
        rows = {row['strategy']: row for row in decision['rows']}
        self.assertEqual(rows['benchmark']['eligibility'], 'excluded')
        self.assertIn('Single-security concentration', rows['benchmark']['reasons'][0])
        self.assertEqual(rows['harvest']['eligibility'], 'feasible')

    def test_liquidity_screens_shortfalls_and_ranks_cash_need_outcomes(self):
        config, history = flat_case()
        history['prices']['AAA'][-1] = 110
        history['prices']['CCC'][-1] = 90
        request = dict(mode='historical', config=config, history=history, data_source='uploaded',
                       compare_exposures=True)
        need = dict(date='2021-01-01', amount=250_000)
        result = run_observed_study(dict(request, client_limits={'liquidity_need': need}))
        rows = {row['strategy']: row for row in result['decision']['rows']}
        self.assertAlmostEqual(rows['harvest']['liquidity_funded'], 250_000)
        self.assertEqual(rows['harvest']['liquidity_execution_date'], '2021-02-01')
        self.assertAlmostEqual(result['results']['harvest']['summary']['terminal_after_tax_wealth'], 1_122_000)
        self.assertAlmostEqual(rows['harvest']['terminal_after_tax_wealth'], 1_091_500)
        self.assertEqual(rows['150/50 with harvesting']['liquidity_status'], 'funded')
        self.assertEqual(result, run_observed_study(result['request']))

        need = dict(need, amount=2_000_000)
        decision = run_observed_study(dict(request, client_limits={'liquidity_need': need}))['decision']
        self.assertEqual(decision['leaders'], [])
        self.assertTrue(all(row['eligibility'] == 'excluded' for row in decision['rows']))
        self.assertTrue(all(row['liquidity_shortfall'] > 0 for row in decision['rows']))

    def test_unavailable_liquidity_benchmark_does_not_block_funded_candidate(self):
        config, history = flat_case()
        need = dict(date='2021-01-01', amount=100_000)
        candidate = simulate_observed(config, history, dict(mode='liquidity', **need))
        decision = summarize_decision(self.runs, limits={'liquidity_need': need},
                                      liquidity_runs={'harvest': candidate, 'benchmark': {'error': 'Insolvent'}})
        self.assertEqual(decision['leaders'], ['harvest'])
        self.assertEqual(decision['leader_comparisons'], {})
        self.assertIsNone(decision['rows'][0]['tracking_error_pct'])
        self.assertEqual(decision['rows'][1]['liquidity_status'], 'unavailable')

    def test_ties_and_mismatched_sessions(self):
        extra = {'identical': deepcopy(self.runs['harvest'])}
        self.assertEqual(summarize_decision(self.runs, exposure_runs=extra)['leaders'], ['harvest', 'identical'])
        extra['identical']['daily'][0]['date'] = '1900-01-01'
        with self.assertRaisesRegex(ValueError, 'same observed sessions'):
            summarize_decision(self.runs, exposure_runs=extra)

    def test_rejects_invalid_limits(self):
        for limits in ({'max_drawdown_pct': -1}, {'max_gross_exposure_pct': float('inf')},
                       {'forbid_margin_liquidation': 'yes'}, {'misspelled_key': True},
                       {'max_single_name_gross_weight_pct': 110},
                       {'liquidity_need': {'date': 'invalid', 'amount': 100}},
                       {'liquidity_need': {'date': '2021-01-01', 'amount': 0}}):
            with self.subTest(limits=limits), self.assertRaises(ValueError):
                summarize_decision(self.runs, limits=limits)


if __name__ == '__main__':
    unittest.main()
