"""Shared dependencies for the review-web modules.

Holds the process-wide sync lock and the single KankaClient factory so every
route module shares one lock and tests share one patch target
(``review.web.deps.KankaClient``).
"""

import threading

from kanka_wiki_updater.core.kanka_client import KankaClient

# Process-wide lock serializing Kanka mutations (apply/revert/regenerate
# paths) and SSE buffer registration.  Every apply/revert path holds it.
# Reentrant: the journal-revert worker holds this lock for the whole revert
# while its SSE emitter appends frames to the job buffer from the same
# thread (``sse._SSECallbackEmitter._append`` acquires it too).
_sync_lock = threading.RLock()


def make_client():
    """Build a fresh KankaClient.

    Single factory so tests can mock one target (``deps.KankaClient``) and
    every call site picks up the mock without per-route patching.
    """
    return KankaClient()
