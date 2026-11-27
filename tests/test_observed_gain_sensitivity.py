import unittest
from unittest.mock import patch

from p107.observed_engine import PortfolioInfeasible, simulate_observed
from p107.observed_studies import run_observed_study, search_crossings
from test_observed import flat_case


class ObservedGainSensitivity(unittest.TestCase):
    def test_search_reports_direction_ties_and_discontinuous_changes(self):
        self.assertEqual(search_crossings(lambda _: 5, 100, 50)['reason'], 'all_sampled_ahead')
        self.assertEqual(search_crossings(lambda _: -5, 100, 50)['reason'], 'all_sampled_behind')
        self.assertEqual(search_crossings(lambda _: 0, 100, 50)['reason'], 'tied_at_all_grid_points')
        jump = search_crossings(lambda amount: -100 if amount < 30 else 100, 100, 50)
        self.assertEqual(jump['reason'], 'unresolved_sign_change')
        self.assertEqual(jump['roots_usd'], [])

    def test_search_retains_failed_bracket_midpoint(self):
        search = search_crossings(lambda amount: None if amount == 25 else amount - 30, 100, 50)
        self.assertEqual(search['reason'], 'incomplete')
        self.assertEqual(search['failed_amounts_usd'], [25])
        self.assertEqual(search['unresolved_brackets'], [
            {'lower_usd': 0, 'upper_usd': 50, 'reason': 'failed_evaluation'}
        ])
        self.assertEqual(search['roots_usd'], [])

    def test_year_and_character_comparisons_include_losses_and_replay(self):
        config, history = flat_case()
        history['prices']['AAA'][-1] = 90
        request = dict(mode='one_time', config=config, data_source='uploaded', history=history,
                       event_year=2021, compare_year=2023, compare_characters=True,
                       search_max=1000, search_step=500)
        result = run_observed_study(request)
        variants = {(row['event_year'], row['character']) for row in result['comparison_rows']}
        self.assertEqual(variants, {(2021, 'lt'), (2023, 'st'), (2023, 'lt')})
        rows = result['rows'] + result['comparison_rows']
        core = {(r['event_year'], r['character']): r for r in rows
                if r['strategy'] == 'core_130_30' and r['outside_gain'] == 1e6}
        self.assertAlmostEqual(core[2021, 'st']['remaining_carry_lt'], 130000)
        self.assertAlmostEqual(core[2023, 'st']['cumulative_loss_used_lt'], 130000)
        self.assertAlmostEqual(core[2023, 'st']['cumulative_tax_offset_from_losses'], 52000)
        self.assertAlmostEqual(core[2023, 'lt']['cumulative_tax_offset_from_losses'], 26000)
        for change in result['gain_gap_changes']:
            self.assertAlmostEqual(change['gap_change'],
                                   change['price_and_dividend_change'] + change['cost_contribution_change']
                                   + change['tax_contribution_change'])
        self.assertEqual(result, run_observed_study(result['request']))

    def test_infeasible_strategy_does_not_erase_other_results(self):
        config, history = flat_case()
        request = dict(mode='one_time', config=config, data_source='uploaded', history=history,
                       event_year=2021, search_max=1e6, search_step=5e5)

        def controlled_run(scenario, data):
            if (scenario['short_exposure_pct'] == 30
                    and scenario['outside_gain_events'][0]['amount'] == 1e6):
                raise PortfolioInfeasible('Account is insolvent before rebalance')
            return simulate_observed(scenario, data)

        with patch('p107.observed_studies.simulate_observed', side_effect=controlled_run):
            result = run_observed_study(request)
        rows = {row['strategy']: row for row in result['rows'] if row['outside_gain'] == 1e6}
        self.assertEqual(rows['core_130_30']['status'], 'failed')
        self.assertIsNone(rows['core_130_30']['terminal_after_tax_wealth'])
        self.assertEqual(rows['index']['status'], 'completed')
        for search in result['searches']:
            self.assertEqual(search['reason'], 'incomplete')
            self.assertEqual(search['failed_amounts_usd'], [1e6])
            self.assertIsNone(search['curve'][-1]['delta'])
        self.assertEqual(result['scenario_failures'][0]['strategy'], 'core_130_30')
