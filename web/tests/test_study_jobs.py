from contextlib import closing
import csv
import http.client
import io
import json
from pathlib import Path
import sys
from threading import Event, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server


class StudyJobsHttpTests(unittest.TestCase):
    def request(self, method, path, data=None):
        with self.connection() as conn:
            headers = {'Content-Type': 'application/json'} if data is not None else {}
            conn.request(method, path, json.dumps(data) if data is not None else None, headers)
            response = conn.getresponse()
            body = response.read()
            if response.getheader('Content-Type').startswith('application/json'):
                body = json.loads(body)
            return response.status, body

    def connection(self):
        return closing(http.client.HTTPConnection('127.0.0.1', self.app.server_port, timeout=3))

    def test_cancelled_job_retains_result_and_download(self):
        running = Event()

        def cohort(request, *, should_cancel, cohort_progress):
            cohort_progress(2, 1, 1)
            running.set()
            deadline = monotonic() + 3
            while not should_cancel():
                if monotonic() > deadline:
                    raise RuntimeError('Test timed out waiting for job cancellation')
                sleep(.01)
            return {'request': request, 'mode': 'cohort', 'run_id': 'sample-run',
                    'cancelled': True, 'draw_manifest': [{'sample_id': 1}, {'sample_id': 2}],
                    'rows': [{'sample_id': 1, 'status': 'completed', 'wealth': 100},
                             {'sample_id': 2, 'status': 'failed', 'error': 'infeasible'}]}

        with patch.object(server, 'run_observed_study', cohort):
            self.app = server.AppServer(('127.0.0.1', 0))
        thread = Thread(target=self.app.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.app.server_close)
        self.addCleanup(self.app.shutdown)

        submit = '/api/studies/jobs'
        request = {'mode': 'cohort', 'engine': 'historical_lots', 'samples': 4}
        status, job = self.request('POST', submit, request)
        self.assertEqual(status, 202)
        path = f"{submit}/{job['job_id']}"
        self.assertTrue(running.wait(2))
        status, state = self.request('GET', path)
        self.assertEqual(status, 200)
        self.assertEqual((state['completed'], state['succeeded'], state['failed'], state['total']), (2, 1, 1, 4))
        self.assertEqual(self.request('POST', submit, request)[0], 409)
        self.assertEqual(self.request('GET', path + '/result')[0], 409)
        self.assertEqual(self.request('POST', path + '/cancel')[0], 200)
        deadline = monotonic() + 2
        while state['status'] != 'cancelled' and monotonic() < deadline:
            sleep(.01)
            status, state = self.request('GET', path)
        self.assertEqual(state['status'], 'cancelled')
        self.assertGreaterEqual(state['elapsed_seconds'], 0)
        status, result = self.request('GET', path + '/result')
        self.assertEqual(status, 200)
        self.assertTrue(result['cancelled'])
        status, archive = self.request('GET', f"/api/studies/download/{state['run_id']}")
        self.assertEqual(status, 200)
        with zipfile.ZipFile(io.BytesIO(archive)) as contents:
            rows = list(csv.DictReader(contents.read('summary.csv').decode('utf-8-sig').splitlines()))
            self.assertEqual(rows[1]['error'], 'infeasible')
            self.assertIn('draw_manifest.json', contents.namelist())
