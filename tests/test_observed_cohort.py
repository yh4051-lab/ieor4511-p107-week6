"""Regression checks for deterministic workers, cancellation, and failed draws."""
import unittest

from p107.observed_studies import run_observed_study
from test_observed import flat_case


def request():
    config, history = flat_case()
    config.update(universe=['AAA', 'CCC'], universe_kind='fixed_research_universe')
    return dict(mode='cohort', engine='historical_lots', config=config, history=history,
                data_source='uploaded', samples=12, seed=4511, long_count=1, short_count=1)


class ObservedCohort(unittest.TestCase):
    def test_workers_preserve_draws_and_statistics(self):
        serial = run_observed_study(request())
        parallel = run_observed_study(dict(request(), workers=2))
        for key in ('rows', 'draw_manifest', 'convergence', 'conditional_win_interval'):
            self.assertEqual(serial[key], parallel[key], key)
        self.assertEqual(serial['unique_portfolio_count'], 2)
        self.assertEqual(serial['completed_count'], 12)
        self.assertEqual(serial['conditional_win_fraction'], 0)

    def test_cancelled_prefix_replays_offline(self):
        counts = []
        result = run_observed_study(dict(request(), workers=2),
                                    should_cancel=lambda: len(counts) == 3,
                                    cohort_progress=lambda *counts_at_draw: counts.append(counts_at_draw))
        self.assertEqual(counts[-1], (3, 3, 0))
        self.assertTrue(result['cancelled'])
        self.assertEqual(result['processed_count'], 3)
        self.assertEqual(len(result['draw_manifest']), 12)
        self.assertEqual(result, run_observed_study(result['request']))

    def test_insolvent_draws_are_retained(self):
        payload = request()
        payload['history']['prices']['AAA'][-1] = 1000
        payload['config']['maintenance_equity_to_gross_pct'] = 30
        result = run_observed_study(payload)
        self.assertGreater(result['failed_count'], 0)
        self.assertGreater(result['completed_count'], 0)
        self.assertEqual(result['failed_count']+result['completed_count'], 12)
        self.assertEqual(sum(row['count'] for row in result['failure_reasons']), result['failed_count'])
        self.assertEqual(result['conditional_win_fraction'], 1)
        self.assertLess(result['benchmark_win_fraction'], 1)

    def test_historical_decision_retains_index_when_leveraged_candidates_fail(self):
        payload = dict(request(), mode='historical', compare_exposures=True)
        payload['history']['prices']['CCC'][-1] = 1000
        payload['config']['maintenance_equity_to_gross_pct'] = 30
        result = run_observed_study(payload)
        self.assertIn('error', result['results']['harvest'])
        self.assertIsNone(result['harvesting_benefit'])
        self.assertTrue(result['decision']['leaders'])
        self.assertNotIn('harvest', result['decision']['leaders'])
        self.assertTrue(any(row['eligibility'] == 'unavailable'
                            for row in result['decision']['rows']))


if __name__ == '__main__':
    unittest.main()
