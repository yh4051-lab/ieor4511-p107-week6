"""Bounded background execution for observed-price portfolio sampling."""

from dataclasses import dataclass, field
import logging
from threading import Event, Lock, Thread
from time import monotonic
from uuid import uuid4


@dataclass
class CohortJob:
    total: int
    state: str = 'queued'
    completed: int = 0
    succeeded: int = 0
    failed: int = 0
    started: float = field(default_factory=monotonic)
    finished: float | None = None
    stop: Event = field(default_factory=Event)
    run_id: str | None = None
    error: str | None = None

    def snapshot(self, job_id):
        return {
            'job_id': job_id, 'status': self.state,
            'completed': self.completed, 'succeeded': self.succeeded,
            'failed': self.failed, 'total': self.total,
            'elapsed_seconds': round((self.finished or monotonic()) - self.started, 3),
            'run_id': self.run_id, 'error': self.error,
        }


class StudyBusyError(RuntimeError):
    """A background study is currently using the cohort worker budget."""


class CohortJobs:
    def __init__(self, runner, save_result):
        self._runner = runner
        self._save_result = save_result
        self._lock = Lock()
        self._jobs = {}

    def start(self, request):
        if (not isinstance(request, dict) or request.get('mode') != 'cohort'
                or request.get('engine') != 'historical_lots'):
            raise ValueError('Choose historical tax-lot portfolio sampling for background execution.')
        total = request.get('samples', 100)
        if type(total) is not int or not 1 <= total <= 5000:
            raise ValueError('Choose a sample count from 1 to 5,000.')
        with self._lock:
            if any(job.finished is None for job in self._jobs.values()):
                raise StudyBusyError('A portfolio sampling job is already running.')
            job_id = uuid4().hex
            job = self._jobs[job_id] = CohortJob(total)
            Thread(target=self._run, args=(job, request), daemon=True, name='p107-cohort').start()
            while len(self._jobs) > 10:
                self._jobs.pop(next(iter(self._jobs)))
            return job.snapshot(job_id)

    def status(self, job_id):
        with self._lock:
            job = self._jobs.get(job_id)
            return job.snapshot(job_id) if job else None

    def cancel(self, job_id):
        with self._lock:
            job = self._jobs.get(job_id)
            if job and job.finished is None:
                job.state = 'cancelling'
                job.stop.set()
            return job.snapshot(job_id) if job else None

    def close(self):
        with self._lock:
            for job in self._jobs.values():
                if job.finished is None:
                    job.stop.set()

    def _run(self, job, request):
        def progress(completed, succeeded, failed):
            with self._lock:
                job.completed = completed
                job.succeeded = succeeded
                job.failed = failed

        with self._lock:
            if job.state == 'queued':
                job.state = 'running'
        try:
            result = self._runner(request, should_cancel=job.stop.is_set, cohort_progress=progress)
            self._save_result(result)
            state = 'cancelled' if result.get('cancelled') else 'completed'
            run_id, error = result['run_id'], None
        except (ValueError, TypeError, KeyError) as exc:
            state, run_id, error = 'failed', None, str(exc)
        except Exception:
            logging.exception('Portfolio sampling job failed')
            state, run_id, error = 'failed', None, 'The portfolio sampling job could not finish.'
        with self._lock:
            job.state = state
            job.run_id = run_id
            job.error = error
            job.finished = monotonic()
