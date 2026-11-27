"""Hand-checked exposure, replacement and risk diagnostics."""
from datetime import date
import unittest

from p107.observed_engine import simulate_observed
from p107.observed_studies import run_observed_study, strategy_config
from test_observed import flat_case


class ObservedRisk(unittest.TestCase):
    def test_switch_rebalances_and_tracks_actual_replacement_holding(self):
        config, data = flat_case()
        config['transaction_pct'] = 0.05
        data['prices']['AAA'][1:] = [80.] * (len(data['dates']) - 1)
        result = simulate_observed(config, data)
        opened, closed = result['daily'][2:4]
        self.assertEqual(opened['rebalance_reason'], 'switch_rebalance')
        self.assertAlmostEqual(opened['post_rebalance_max_deviation_pct'], 0, places=6)
        self.assertAlmostEqual(opened['gross_pct'], 160, places=6)
        self.assertAlmostEqual(opened['net_pct'], 100, places=6)
        self.assertEqual(opened['active_substitutes'], ['BBB'])
        self.assertGreater(opened['replacement_gross_mv'], 0)
        self.assertEqual(closed['active_substitutes'], [])
        self.assertAlmostEqual(closed['post_rebalance_max_deviation_pct'], 0, places=6)
        holding_days = (date.fromisoformat(closed['date']) - date.fromisoformat(opened['date'])).days
        self.assertEqual(result['replacement_holding_calendar_days'], {'BBB': holding_days})
        self.assertEqual(result['summary']['replacement_position_days'], holding_days)
        self.assertGreater(result['summary']['replacement_transaction_cost'], 0)

    def test_margin_event_records_pre_liquidation_trigger(self):
        config, data = flat_case()
        config.update(maintenance_equity_to_gross_pct=50, transaction_pct=0.05)
        data['prices']['CCC'][3:] = [200.] * (len(data['dates']) - 3)
        result = simulate_observed(config, data)
        event, = result['events']
        self.assertEqual(event['event'], 'margin_liquidation')
        self.assertLess(event['trigger_equity_to_gross_pct'], event['maintenance_threshold_pct'])
        self.assertAlmostEqual(event['trigger_equity_to_gross_pct'], 100*event['trigger_equity']/event['trigger_gross'])
        self.assertGreater(event['liquidation_fees'], 0)
        self.assertTrue(result['daily'][3]['margin_liquidated'])
        self.assertEqual(result['daily'][3]['gross_pct'], 0)

    def test_risk_removes_external_cash_flow_and_counts_only_free_cash(self):
        config, data = flat_case()
        benchmark = strategy_config(config, 'index')
        benchmark['outside_gain_events'] = [dict(year=2019, amount=100000, character='st')]
        result = simulate_observed(benchmark, data)
        self.assertAlmostEqual(result['daily'][1]['wealth_return'], 0)
        self.assertAlmostEqual(result['daily'][2]['wealth_return'], -40000/1100000)
        self.assertEqual(result['summary']['idle_cash_calendar_days'], 0)
        self.assertEqual(result['summary']['max_single_name_gross_weight_pct'], 100)
        self.assertAlmostEqual(result['summary']['max_drawdown_pct'], 100*40000/1100000)
        self.assertGreater(result['summary']['annualized_volatility_pct'], 0)

        data['dividends']['SPY'][1] = 1
        result = simulate_observed(benchmark, data)
        expected_days = (date.fromisoformat(data['dates'][-1]) - date.fromisoformat(data['dates'][1])).days
        self.assertEqual(result['summary']['idle_cash_calendar_days'], expected_days)

    def test_exposure_comparison_keeps_controls_and_reports_insolvency(self):
        config, data = flat_case()
        config['maintenance_equity_to_gross_pct'] = 30
        data['prices']['AAA'][3:] = [45.] * (len(data['dates']) - 3)
        request = dict(mode='historical', config=config, history=data, data_source='uploaded')
        base = run_observed_study(request)
        expanded = run_observed_study(dict(request, compare_exposures=True))
        self.assertNotIn('exposure_comparison', base)
        self.assertEqual(base['results'], expanded['results'])
        rows = {r['label']: r for r in expanded['exposure_comparison']}
        self.assertEqual(rows['Index ETF']['annualized_tracking_error_pct'], 0)
        self.assertAlmostEqual(rows['130/30 with harvesting']['annualized_tracking_error_pct'],
                               rows['130/30 with harvesting']['annualized_volatility_pct'])
        self.assertEqual(rows['150/50 with harvesting']['status'], 'completed')
        self.assertEqual(rows['150/50 with harvesting']['margin_liquidations'], 1)
        self.assertEqual(rows['200/100 with harvesting']['status'], 'failed')
        self.assertIn('Insolvent', rows['200/100 with harvesting']['failure_reason'])
        self.assertEqual(expanded, run_observed_study(expanded['request']))

    def test_long_only_book_marks_short_exposure_presets_unavailable(self):
        config, data = flat_case()
        config.update(positions=config['positions'][:1], long_exposure_pct=100, short_exposure_pct=0)
        result = run_observed_study(dict(mode='historical', config=config, history=data,
                                         data_source='uploaded', compare_exposures=True))
        exposures = {row['label']: row for row in result['exposure_comparison']}
        self.assertEqual(exposures['100/0 with harvesting']['status'], 'completed')
        decisions = {row['strategy']: row for row in result['decision']['rows']}
        for label in ('130/30 with harvesting', '150/50 with harvesting', '200/100 with harvesting'):
            self.assertEqual(exposures[label]['status'], 'unavailable')
            self.assertIn('requires a short position', exposures[label]['failure_reason'])
            self.assertEqual(decisions[label]['eligibility'], 'unavailable')
