"""Named schema for proposal dicts (S-N2).

Proposals are the unit of work between the ingest pipeline and human review:
producers (:mod:`kanka_wiki_updater.sync.ingest_journal`,
:mod:`kanka_wiki_updater.sync.synopsis_generator`) build them, they round-trip
as JSON through the SQLite ``proposals`` table (``core/state.py``), and
consumers (:mod:`kanka_wiki_updater.sync.sync_engine`, ``review/web``,
``cli/revert.py``) apply or undo them.

The wire format stays ``dict`` — proposals round-trip as JSON, the web UI edits
arbitrary keys, and consumers read defensively with ``.get()``.  This module
makes the convention explicit and typed at zero runtime cost:

- :class:`Proposal` / :class:`RelationChange` — ``total=False`` TypedDicts
  covering the union of keys any producer/consumer pair agrees on.
- :class:`LLMErrorStub` — the three-state ``build_synopsis_proposal`` return
  (``None`` | error stub | full proposal) as a *named* type; detect stubs with
  :func:`is_llm_error_stub` instead of duck-typing ``'_llm_error' in x``.
- :data:`APPLY_RESULT_KEYS` — single source for the keys
  ``sync_engine.apply_proposal`` mutates onto a proposal in place (and that
  ``review/web/routes_review.py`` must carry over after a queue reload).
- :func:`make_new_entity_proposal` / :func:`make_error_proposal` — the two
  proposal literals previously hand-built inline in ``ingest_journal``.
- :func:`validate_proposal` — per-type required-key check used by
  ``sync_engine.apply_proposal``'s guard.
"""

from __future__ import annotations

from typing import Any, TypedDict

from kanka_wiki_updater.core import config
from kanka_wiki_updater.core.text_utils import looks_truncated
from kanka_wiki_updater.sync.sync_events import (
    PROPOSAL_STATUS_PENDING,
    PROPOSAL_TYPE_NEW_ENTITY,
    PROPOSAL_TYPE_UPDATE,
)


class RelationChange(TypedDict, total=False):
    """One proposed relation change (LLM-extracted, human-reviewable).

    Keys are a union across producers: ingest LLM output, reciprocal
    generation, and review-UI enrichment (``_type_status`` / ``similar_types``).
    """

    action: str
    target_name: str
    relation: str
    attitude: Any  # str label or numeric delta, depending on producer
    attitude_delta: Any
    reason: str
    owner_name: str
    similar_types: list[str]
    _type_status: str  # 'known' | 'new_suggested' (review-UI enrichment)


class Proposal(TypedDict, total=False):
    """Union of update, new-entity, and apply-result proposal keys.

    ``total=False``: producers fill in what they have; apply-result keys
    (``created_*``, ``relation_results``) only appear after
    ``sync_engine.apply_proposal`` has succeeded.  Dicts stay the wire format
    (SQLite JSON round-trip, arbitrary web-UI edits) — this schema documents
    and validates the convention, it does not replace it.
    """

    # Identity
    proposal_type: str  # PROPOSAL_TYPE_UPDATE | PROPOSAL_TYPE_NEW_ENTITY
    entity_id: Any  # cross-entity-type Kanka id
    entity_kind: str
    entity_local_id: Any
    entity_name: str
    suggested_type: str  # new-entity proposals only
    # Synopsis
    draft_entry: str  # new-entity proposals only
    proposed_entry: str
    previous_entry: str
    previous_entry_full: str  # verbatim Kanka text incl. citation tags
    change_summary: str
    reason: str
    # Provenance
    source_journal: str
    _journal_id: Any
    _source_journal_url: str | None
    # Relations & flags
    relation_changes: list[RelationChange]
    uncertain: list[Any]
    truncated: bool
    _info_loss_warning: str | None
    # Queue status
    status: str  # PROPOSAL_STATUS_*
    # LLM-failure stubs
    _llm_error: str
    # Apply-result keys (mutated in place by sync_engine.apply_proposal —
    # see APPLY_RESULT_KEYS; revert tooling depends on them)
    created_local_id: Any
    created_kind: str
    created_entity_id: Any
    relation_results: list[Any]


class LLMErrorStub(TypedDict):
    """Minimal retryable stub queued when an LLM call fails.

    ``build_synopsis_proposal`` returns ``Proposal | LLMErrorStub | None``.
    Detect with :func:`is_llm_error_stub` rather than duck-typing.
    """

    _llm_error: str


# Keys apply_proposal writes back onto a proposal in place (the mutation
# contract in its docstring).  The web routes must carry them over to the
# reloaded queue copy — otherwise revert tooling loses the data it needs.
# Single source: routes_review.py iterates this instead of hand-copying.
APPLY_RESULT_KEYS = ('created_local_id', 'created_kind', 'created_entity_id', 'relation_results')


def build_journal_url(journal_id) -> str:
    """Build a web URL to view the source journal entry in Kanka's UI."""
    return f'https://app.kanka.io/campaigns/{config.KANKA_CAMPAIGN_ID}/journal/{journal_id}'


def is_llm_error_stub(x: object) -> bool:
    """Return True if *x* is an LLM-error stub (``{'_llm_error': ...}``).

    A *full* error proposal queued by the ingest fallback carries both
    ``proposal_type`` and ``_llm_error`` — those are real :class:`Proposal`
    dicts, not stubs, and this returns False for them (matching the ingest
    dispatch order: proposal-typed dicts are checked first).
    """
    return isinstance(x, dict) and '_llm_error' in x and 'proposal_type' not in x


def _journal_id_of(journal) -> Any:
    """Extract the journal id from a dict or attribute-style journal object."""
    if isinstance(journal, dict):
        return journal.get('id')
    return getattr(journal, 'id', None)


def _journal_name_of(journal) -> str | None:
    """Extract the journal name from a dict or attribute-style journal object."""
    if isinstance(journal, dict):
        return journal.get('name')
    return getattr(journal, 'name', None)


def make_new_entity_proposal(
    *,
    name: str,
    suggested_type: str,
    draft_entry: str,
    reason: str,
    journal,
) -> Proposal:
    """Build a new-entity proposal ready to be queued.

    Single constructor for the new-entity literal (migrated from
    ``ingest_journal``).  *draft_entry* is stored verbatim; the ``truncated``
    flag is computed from its stripped form, matching the previous inline
    behaviour.
    """
    journal_id = _journal_id_of(journal)
    return {
        'proposal_type': PROPOSAL_TYPE_NEW_ENTITY,
        'entity_name': name,
        'suggested_type': suggested_type,
        'draft_entry': draft_entry,
        'reason': reason,
        'source_journal': _journal_name_of(journal),
        '_journal_id': journal_id,
        '_source_journal_url': build_journal_url(journal_id) if journal_id else None,
        'truncated': looks_truncated((draft_entry or '').strip()),
        'status': PROPOSAL_STATUS_PENDING,
    }


def make_error_proposal(
    *,
    entity_id,
    entity_kind: str,
    entity_local_id,
    entity_name: str,
    journal,
    error: str,
    previous_entry: str = '',
) -> Proposal:
    """Build a retryable stub proposal for a failed LLM call.

    Single constructor for the LLM-error fallback literal (migrated from
    ``ingest_journal``).  The queue keeps the stub so the user can regenerate
    it from the review UI; ``sync_engine.apply_proposal``'s guard rejects it
    (via ``_llm_error``) until then.  *previous_entry* (the entity's entry at
    ingest time) fills both ``previous_entry`` and ``previous_entry_full`` —
    the stub is never applied, so the citation-verbatim distinction doesn't
    matter here.
    """
    journal_id = _journal_id_of(journal)
    return {
        'proposal_type': PROPOSAL_TYPE_UPDATE,
        'entity_id': entity_id,
        'entity_kind': entity_kind,
        'entity_local_id': entity_local_id,
        'entity_name': entity_name,
        'source_journal': _journal_name_of(journal),
        '_journal_id': journal_id,
        '_source_journal_url': build_journal_url(journal_id) if journal_id else None,
        'previous_entry': previous_entry,
        'previous_entry_full': previous_entry,
        'proposed_entry': '',
        'change_summary': '',
        'relation_changes': [],
        'uncertain': [],
        'truncated': False,
        '_llm_error': error,
        'status': PROPOSAL_STATUS_PENDING,
    }


def validate_proposal(proposal: object) -> list[str]:
    """Per-type required-key check for a queued proposal.

    Returns a list of human-readable error strings; an empty list means the
    proposal is schema-valid.  Never raises — callers (the
    ``sync_engine.apply_proposal`` guard) fold the errors into their
    structured ``{'ok': False, 'message': ...}`` result.

    Checks key *presence* (not value truthiness); the apply guard keeps its
    own semantic checks (empty ``proposed_entry``, ``_llm_error`` flag).
    """
    if not isinstance(proposal, dict):
        return [f'proposal is not a dict (got {type(proposal).__name__})']
    errors: list[str] = []
    ptype = proposal.get('proposal_type')
    if ptype == PROPOSAL_TYPE_UPDATE:
        for key in ('entity_id', 'entity_local_id', 'proposed_entry'):
            if proposal.get(key) is None:
                errors.append(f'missing required key {key!r} for an update proposal')
    elif ptype == PROPOSAL_TYPE_NEW_ENTITY:
        for key in ('entity_name', 'suggested_type', 'draft_entry'):
            if proposal.get(key) is None:
                errors.append(f'missing required key {key!r} for a new-entity proposal')
    else:
        errors.append(f'unknown proposal_type {ptype!r}')
    return errors
