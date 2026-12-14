"""Sync pipeline orchestrator: job lifecycle, progress tracking, and execution.

This module owns all business logic for running the ingest pipeline in a
background thread with structured progress callbacks.  It is importable
standalone — no Flask or web dependencies.

Both the web frontend (review_web.py) and the eventual TUI frontend use this
module to start, monitor, and cancel sync runs.

Job lifecycle
-------------
Jobs move through ``pending -> running -> completed|error|cancelled``.
When callbacks or buffers need the job ID before the worker thread starts,
use the two-phase API:

    job_id = create_job()       # registers a 'pending' record
    ...                         # attach buffers / build callbacks
    start_job(job_id, body)     # body(cancel_event) runs in a thread

:func:`start_sync` is a convenience wrapper for the standard ingest body.
Cancellation is real: :func:`cancel_sync` sets the job's own
``cancel_event``, which ``run_ingest`` checks between journals and between
entities, so ingest stops at the next checkpoint.

The job store is bounded: terminal jobs are evicted past ``_MAX_JOBS`` or
after ``_TERMINAL_TTL`` seconds, and stale ``pending`` records (created but
never started) are reaped after the TTL.  Running jobs are never evicted.

Usage
-----
    from kanka_wiki_updater.sync.sync_orchestrator import start_sync, cancel_sync, get_job_status

    job_id = start_sync(callbacks=callbacks)
    status = get_job_status(job_id)  # {'status': 'running', 'error': None, ...}
    cancel_sync(job_id)              # ingest stops at the next checkpoint
"""

import sys
import threading
import time
import traceback
from pathlib import Path

# ---------------------------------------------------------------------------
# Dynamic imports for package + direct-execution compatibility
# ---------------------------------------------------------------------------

if __name__ == '__main__' and __package__ is None:
    _sys_path_0 = str(Path(__file__).resolve().parent.parent)
    if _sys_path_0 not in sys.path:
        sys.path.insert(0, _sys_path_0)

try:
    from .core import config as pkg_config
    from .ingest_journal import run_ingest
except ImportError:
    from kanka_wiki_updater.core import config as pkg_config  # type: ignore[no-redef]
    from kanka_wiki_updater.sync.ingest_journal import run_ingest  # type: ignore[import-not-found,assignment]

try:
    from .core.kanka_client import KankaClient
except ImportError:
    from kanka_wiki_updater.core.kanka_client import KankaClient  # type: ignore[import-not-found,assignment]

# ---------------------------------------------------------------------------
# Job state (protected by _lock)
# ---------------------------------------------------------------------------

_job_counter = [0]
_jobs: dict[str, dict] = {}
_lock = threading.Lock()

# Bounded-store policy: terminal jobs are evicted once more than _MAX_JOBS
# records exist (oldest first) or once they are older than _TERMINAL_TTL
# seconds; stale 'pending' records are reaped after the TTL.  Running jobs
# are never evicted.
_MAX_JOBS = 50
_TERMINAL_TTL = 3600

_TERMINAL_STATUSES = ('completed', 'error', 'cancelled')


def _next_job_id(prefix='sync'):
    """Generate a unique job ID like ``'sync-1'`` or ``'retry-2'``.

    Caller must hold ``_lock``.
    """
    _job_counter[0] += 1
    return f'{prefix}-{_job_counter[0]}'


def _evict_locked():
    """Drop stale terminal/pending jobs.  Caller must hold ``_lock``.

    Never evicts running jobs.  Terminal jobs are evicted oldest-first once
    the registry exceeds ``_MAX_JOBS`` or a job is older than
    ``_TERMINAL_TTL``; ``pending`` jobs older than the TTL are reaped too
    (they should have been started immediately after creation).
    """
    now = time.time()
    stale_pending = [
        jid
        for jid, job in _jobs.items()
        if job['status'] == 'pending' and now - job.get('_registered_at', now) > _TERMINAL_TTL
    ]
    for jid in stale_pending:
        del _jobs[jid]

    terminal = sorted(
        ((jid, job) for jid, job in _jobs.items() if job['status'] in _TERMINAL_STATUSES),
        key=lambda item: item[1].get('finished_at') or 0,
    )
    for jid, job in terminal:
        expired = now - (job.get('finished_at') or 0) > _TERMINAL_TTL
        over_cap = len(_jobs) > _MAX_JOBS
        if not (expired or over_cap):
            break
        del _jobs[jid]


# ── Progress helpers (thread-safe) ──────────────────────────────────────────


def get_entity_progress(job_id):
    """Return the entity progress dict for *job_id*, creating it if needed."""
    job = _jobs.get(job_id)
    if job is None:
        return None
    with _lock:
        if 'progress' not in job:
            job['progress'] = {}
        return job['progress']


def set_entity_status(job_id, key, status, **extra):
    """Update (or create) an entity progress entry under the lock.

    Parameters
    ----------
    job_id : str
    key : tuple[str, str]
        ``(journal_name, entity_name)`` — the dict key.
    status : str
        One of ENTITY_STATUSES from sync_events.
    **extra
        Additional fields (e.g. ``error_message``, ``source_journal_url``).
    """
    # Import here to avoid circular imports at module load time
    from .sync_events import ENTITY_STATUSES

    if status not in ENTITY_STATUSES:
        raise ValueError(f'Invalid entity status {status!r}; must be one of {ENTITY_STATUSES}')
    progress = get_entity_progress(job_id)
    if progress is None:
        return
    with _lock:
        entry = progress.get(key, {})
        entry['name'] = key[1]
        entry['journal_name'] = key[0]
        entry['status'] = status
        for k, v in extra.items():
            if v is not None:
                entry[k] = v
        progress[key] = entry


# ── Public API ──────────────────────────────────────────────────────────────


def create_job(id_prefix='sync'):
    """Register a new pending job and return its ID.

    The record starts in ``'pending'`` with its own ``cancel_event``; pair
    it with :func:`start_job` to launch the worker thread.  The two-phase
    API lets callers attach SSE buffers or build callbacks that reference
    the job ID *before* the thread starts.

    Parameters
    ----------
    id_prefix : str, optional
        Prefix for the generated job ID (default ``'sync'``).

    Returns
    -------
    str
        The new job ID.
    """
    with _lock:
        _evict_locked()
        job_id = _next_job_id(id_prefix)
        _jobs[job_id] = {
            'status': 'pending',
            'started_at': None,
            'finished_at': None,
            'progress': {},
            'error': None,
            'cancel_event': threading.Event(),
            '_registered_at': time.time(),
        }
        return job_id


def start_job(job_id, body):
    """Start a managed background job under an existing pending record.

    ``body`` is called with the job's ``cancel_event`` and should return
    when the work is done.  On normal return the job becomes ``'completed'``
    (unless already cancelled); on exception the error message is stored on
    the record (unless already cancelled) and printed to stderr.

    Parameters
    ----------
    job_id : str
        ID from :func:`create_job`.
    body : callable
        ``body(cancel_event)`` — the work to run in the daemon thread.

    Raises
    ------
    KeyError
        If ``job_id`` is unknown.
    ValueError
        If the job is not in ``'pending'`` state (e.g. already started or
        cancelled before start).
    """
    with _lock:
        job = _jobs.get(job_id)
        if job is None:
            raise KeyError(f'Unknown job: {job_id}')
        if job['status'] != 'pending':
            raise ValueError(f'Job {job_id} is not pending (status: {job["status"]})')
        job['status'] = 'running'
        job['started_at'] = time.time()
        cancel_event = job['cancel_event']

    thread = threading.Thread(
        target=_job_runner,
        args=(job_id, body, cancel_event),
        daemon=True,
    )
    thread.start()


def _job_runner(job_id, body, cancel_event):
    """Thread target: run *body*, then record the terminal outcome."""
    try:
        body(cancel_event)
    except Exception as e:
        print(f'[SYNC ERROR] {e}', file=sys.stderr, flush=True)
        traceback.print_exc(file=sys.stderr)
        with _lock:
            job = _jobs.get(job_id)
            if job and job['status'] != 'cancelled':
                job['status'] = 'error'
                job['error'] = f'{type(e).__name__}: {e}'
                job['finished_at'] = time.time()
    finally:
        with _lock:
            job = _jobs.get(job_id)
            if job and job['status'] == 'running':
                job['status'] = 'completed'
                job['finished_at'] = time.time()
            _evict_locked()


def start_sync(callbacks, limit=None):
    """Run the ingest pipeline in a background thread.

    Convenience wrapper around :func:`create_job` + :func:`start_job` with
    the standard ``run_ingest`` body.  Prefer the two-phase API when
    callbacks or buffers need the job ID up front.

    Parameters
    ----------
    callbacks : dict[str, callable]
        Callback map as documented in ``ingest_journal.run_ingest``.
    limit : int, optional
        Override for ``JOURNAL_BATCH_LIMIT`` from config.

    Returns
    -------
    str
        A job ID that can be used with :func:`get_job_status` and
        :func:`cancel_sync`.
    """
    job_id = create_job()

    def _body(cancel_event):
        client = KankaClient()
        run_ingest(
            client=client,
            callbacks=callbacks,
            limit=limit if limit is not None else pkg_config.JOURNAL_BATCH_LIMIT,
            cancelled_event=cancel_event,
        )

    start_job(job_id, _body)
    return job_id


def cancel_sync(job_id):
    """Cancel a job: signal its worker thread and mark it cancelled.

    Sets the job's own ``cancel_event`` — ``run_ingest`` checks it between
    journals and between entities, so ingest stops at the next checkpoint
    (in-flight work completes).  Also flips the status immediately so the
    UI sees the cancel right away.

    Parameters
    ----------
    job_id : str
        The ID returned by :func:`create_job` / :func:`start_sync`.

    Returns
    -------
    bool
        ``True`` if the job was found, ``False`` otherwise.  Jobs already
        in a terminal state are left untouched.
    """
    with _lock:
        job = _jobs.get(job_id)
        if job is None:
            return False
        job['cancel_event'].set()
        if job['status'] in _TERMINAL_STATUSES:
            return True
        job['status'] = 'cancelled'
        job['finished_at'] = time.time()
        return True


def get_job_status(job_id):
    """Return status info for a single job.

    Returns
    -------
    dict or None
        ``{'job_id', 'status', 'started_at', 'finished_at', 'progress', 'error'}``
        or ``None`` if the job does not exist.
    """
    with _lock:
        job = _jobs.get(job_id)
        if job is None:
            return None
        return {
            'job_id': job_id,
            'status': job['status'],
            'started_at': job.get('started_at'),
            'finished_at': job.get('finished_at'),
            'progress': dict(job.get('progress', {})),
            'error': job.get('error'),
        }


def list_jobs():
    """Return a summary of all jobs.

    Returns
    -------
    list[dict]
        Each entry has ``job_id``, ``status``, ``started_at``,
        ``finished_at``, ``error`` (no progress data).
    """
    with _lock:
        return [
            {
                'job_id': jid,
                'status': job['status'],
                'started_at': job.get('started_at'),
                'finished_at': job.get('finished_at'),
                'error': job.get('error'),
            }
            for jid, job in _jobs.items()
        ]
