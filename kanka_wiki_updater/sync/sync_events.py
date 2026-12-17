"""Shared event constants and ingest callback contract for the sync pipeline.

Defines the contract between any frontend (web, TUI, CLI) and
``ingest_journal.run_ingest()``: the SSE event type constants used by the web
UI, the accepted entity-progress statuses, the proposal kind/status constants
shared by the sync pipeline, review layer, and CLI, and the callback
signatures that ``run_ingest`` emits.  Importable standalone — no Flask or
web dependencies.

Usage
-----
    from kanka_wiki_updater.sync.sync_events import (
        ENTITY_STATUSES,
        EVENT_ENTITY_PROGRESS,
        IngestCallbacks,
        merge_callbacks,
    )

    callbacks = merge_callbacks({
        'entity_started':       lambda e, j: ...,
        'llm_result':           lambda e, j, ok, data: ...,
        'proposal_queued':      lambda p: ...,
        'new_entity_suggestion':lambda s, j: ...,
        'journal_completed':    lambda j, n_ent, n_sug: ...,
        'sync_started':         lambda total_j, est_e: ...,
        'sync_completed':       lambda total_prop, total_new: ...,
        'sync_phase':           lambda phase, detail: ...,
        'journal_entities_discovered': lambda j, names: ...,
    })

``merge_callbacks`` validates the mapping against :class:`IngestCallbacks`:
unknown keys or non-callable values raise ``ValueError`` instead of being
silently ignored.  Omitted keys fall back to the no-ops from
:func:`default_callbacks`.
"""

from collections.abc import Callable, Mapping
from typing import Any, TypedDict


class IngestCallbacks(TypedDict):
    """Callback signatures emitted by ``ingest_journal.run_ingest``.

    Single source of truth for the ingest callback contract: every key
    ``run_ingest`` may emit is declared here with its parameter types.
    """

    # (entity_name, journal_name)
    entity_started: Callable[[str, str], None]
    # (entity_name, journal_name, ok, data) — data is the LLM result payload or None
    llm_result: Callable[[str, str, bool, dict | None], None]
    # (proposal_dict)
    proposal_queued: Callable[[dict], None]
    # (suggestion_dict, journal_name)
    new_entity_suggestion: Callable[[dict, str], None]
    # (journal_name, entities_processed, suggestions_count)
    journal_completed: Callable[[str, int, int], None]
    # (total_journals, total_entities_estimate) — estimate may be None
    sync_started: Callable[[int, int | None], None]
    # (total_proposals, total_new_entities)
    sync_completed: Callable[[int, int], None]
    # (phase, detail) — startup/progress phase marker (e.g. 'indexing',
    # 'fetching_journals', 'discovered', 'journal').  ``detail`` is a
    # phase-specific dict or None; see the web UI's syncPhaseText for the
    # known phase/detail shapes.
    sync_phase: Callable[[str, dict | None], None]
    # (journal_name, entity_names)
    journal_entities_discovered: Callable[[str, list[str]], None]


def default_callbacks() -> IngestCallbacks:
    """Return a dict of default (no-op) callback functions — one per contract key."""
    return {
        'entity_started': lambda entity_name, journal_name: None,
        'llm_result': lambda entity_name, journal_name, ok, data: None,
        'proposal_queued': lambda proposal_dict: None,
        'new_entity_suggestion': lambda suggestion_dict, journal_name: None,
        'journal_completed': lambda journal_name, entities_processed, suggestions_count: None,
        'sync_started': lambda total_journals, total_entities_estimate: None,
        'sync_completed': lambda total_proposals, total_new_entities: None,
        'sync_phase': lambda phase, detail: None,
        'journal_entities_discovered': lambda journal_name, entity_names: None,
    }


def merge_callbacks(overrides: Mapping[str, Any] | None) -> IngestCallbacks:
    """Validate *overrides* against :class:`IngestCallbacks` and merge over the defaults.

    Raises ``ValueError`` for unknown keys (naming them plus the valid-key list)
    or non-callable values, so a misspelled callback key fails loudly at the
    ``run_ingest`` entry instead of being silently ignored.  ``None`` or an
    empty mapping returns the no-op defaults unchanged.
    """
    merged = default_callbacks()
    if not overrides:
        return merged

    unknown = sorted(key for key in overrides if key not in merged)
    if unknown:
        raise ValueError(f'Unknown callback key(s): {", ".join(unknown)}. Valid keys: {", ".join(sorted(merged))}.')

    non_callable = sorted(key for key, fn in overrides.items() if not callable(fn))
    if non_callable:
        raise ValueError(f'Callback value(s) must be callable; non-callable for: {", ".join(non_callable)}.')

    merged.update(overrides)
    return merged


# ── SSE event type constants ───────────────────────────────────────────────
EVENT_ENTITY_PROGRESS = 'entity_progress'
EVENT_PROPOSAL_PUSHED = 'proposal_pushed'
EVENT_STATUS_CHANGE = 'status_change'
EVENT_SYNC_START = 'sync_start'
EVENT_SYNC_COMPLETE = 'sync_complete'
# Startup/progress phase marker emitted while no entity cards exist yet
# (e.g. 'indexing', 'fetching_journals', 'discovered', 'journal').
EVENT_SYNC_PHASE = 'sync_phase'
# Journal-revert job progress (emitted by the revert web route's worker):
# 'revert_progress' carries per-entry start/done payloads, 'revert_result'
# the final revert_journal result dict.
EVENT_REVERT_PROGRESS = 'revert_progress'
EVENT_REVERT_RESULT = 'revert_result'

# Accepted entity progress statuses
ENTITY_STATUSES = ('pending', 'processing', 'done', 'skipped', 'error')

# ── Proposal contract constants ─────────────────────────────────────────────
# Proposal kinds (the ``proposal_type`` field).  Written by ingest_journal and
# synopsis_generator, branched on by sync_engine / queue_manager / revert, and
# sent to the web UI as the ``type`` field of ``proposal_pushed`` payloads.
PROPOSAL_TYPE_UPDATE = 'update'
PROPOSAL_TYPE_NEW_ENTITY = 'new_entity'
PROPOSAL_TYPES = (PROPOSAL_TYPE_UPDATE, PROPOSAL_TYPE_NEW_ENTITY)

# Proposal statuses (the ``status`` field of a queued proposal).
# NOTE: distinct from ENTITY_STATUSES above — both contain 'pending', but that
# tuple tracks per-entity sync progress, while these track a proposal's
# lifecycle in the review queue.
PROPOSAL_STATUS_PENDING = 'pending'
PROPOSAL_STATUS_APPLIED = 'applied'
PROPOSAL_STATUS_REJECTED = 'rejected'
PROPOSAL_STATUSES = (PROPOSAL_STATUS_PENDING, PROPOSAL_STATUS_APPLIED, PROPOSAL_STATUS_REJECTED)

# Review-request statuses (the ``status`` field of a POST to
# ``/api/proposals/<id>/status``) — distinct from the stored statuses above:
# the two approval requests both map to the stored ``'applied'`` value, and
# ``'rejected'`` maps to itself.  Single home so the request validation in
# the web route and in queue_manager.update_status can't drift apart.
REVIEW_STATUS_APPROVED_ALL = 'approved_all'
REVIEW_STATUS_APPROVED_SYNOPSIS_ONLY = 'approved_synopsis_only'
REVIEW_STATUS_REJECTED = 'rejected'
REVIEW_STATUSES = (REVIEW_STATUS_APPROVED_ALL, REVIEW_STATUS_APPROVED_SYNOPSIS_ONLY, REVIEW_STATUS_REJECTED)
# Subset that triggers a sync apply (as opposed to a pure rejection).
APPLY_REVIEW_STATUSES = (REVIEW_STATUS_APPROVED_ALL, REVIEW_STATUS_APPROVED_SYNOPSIS_ONLY)
