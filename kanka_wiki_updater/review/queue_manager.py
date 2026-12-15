"""Queue I/O and in-memory manipulation for pending changes.

This module owns all read/write operations on the state database as well
as in-place data manipulation (editing proposal text, updating status, managing
relation changes).  It is importable standalone — no Flask or CLI dependencies.

Usage
-----
    from kanka_wiki_updater.review.queue_manager import load_queue, save_queue, edit_proposal_text, ...

All functions are pure (load/save excepted) and operate on individual
proposal dicts as returned by :func:`load_queue`; proposals are addressed by
their stable ``proposal_id`` (see :func:`find_proposal`), never by position.
Proposal dicts follow the named schema in :mod:`kanka_wiki_updater.sync.proposals`
(:class:`~kanka_wiki_updater.sync.proposals.Proposal`).
"""

import logging

from kanka_wiki_updater.core import state
from kanka_wiki_updater.sync.relation_types import RelationTypeTracker, ensure_seeded
from kanka_wiki_updater.sync.sync_events import (
    PROPOSAL_STATUS_APPLIED,
    PROPOSAL_STATUS_REJECTED,
    PROPOSAL_TYPE_NEW_ENTITY,
    REVIEW_STATUS_REJECTED,
    REVIEW_STATUSES,
)

logger = logging.getLogger(__name__)

# Seed default relation types on first run (when persistence file is missing).
# Wrapped in try/except so module import doesn't fail when the DB isn't
# ready yet (e.g. during test collection before fixtures run).
_tracker: RelationTypeTracker | None = None


def _get_tracker():
    """Lazily create and return a tracker that picks up the current DATA_DIR."""
    global _tracker
    if _tracker is None:
        try:
            ensure_seeded()
            _tracker = RelationTypeTracker()  # reads config.DATA_DIR at call time
            _tracker.load()
        except Exception as e:
            # Visible fallback: a corrupt DB would otherwise look identical to
            # a fresh one, silently losing approved-type counts.
            logger.warning('queue_manager: tracker seeding/load failed; starting fresh: %s', e)
            _tracker = RelationTypeTracker()
    return _tracker


# ---------------------------------------------------------------------------
# File I/O
# ---------------------------------------------------------------------------


def load_queue():
    """Load the queue from SQLite and return the full wrapped object.

    After loading, all pending proposals are enriched with ``_type_status``
    and ``similar_types`` fields on their relation changes (backward-compatible;
    old proposals without these fields get them populated automatically).

    Returns
    -------
    dict
        { 'proposals': [...], '_tree_state': {...} }
    """
    data = state.load_queue()
    _get_tracker().enrich_proposals(data['proposals'])
    return data


def save_queue(data):
    """Persist *data* to the SQLite database.

    Accepts either the new wrapped format { proposals: [...], _tree_state: {...} }
    or a plain list for backward compatibility.  When called with a plain list,
    existing ``_tree_state`` is preserved so that every write path keeps the data
    in the wrapped shape.

    Uses :func:`state.save_queue` (which wraps everything in a transaction) to
    prevent lost updates from concurrent writers.
    """
    if isinstance(data, list):
        current = load_queue()
        data = {'proposals': data, '_tree_state': current.get('_tree_state', {})}
    state.save_queue(data)


def get_tracker():
    """Return the module-level RelationTypeTracker instance.

    Callers can use this to add new types, check known labels, etc.
    The tracker is lazily loaded from disk on first access via :func:`load_queue`.
    """
    return _get_tracker()


# ---------------------------------------------------------------------------
# In-memory manipulation helpers
# ---------------------------------------------------------------------------


def find_proposal(queue, proposal_id):
    """Return the proposal dict with this stable ``proposal_id``, or ``None``.

    The single lookup path for ID-addressed mutations; garbage or unknown IDs
    simply don't match, so callers can 404 on ``None``.
    """
    for p in queue:
        if p.get('proposal_id') == proposal_id:
            return p
    return None


def edit_proposal_text(proposal, text):
    """Update the draft or proposed entry text for a proposal (in place).

    Parameters
    ----------
    proposal : dict
        The proposal to mutate.
    text : str
        The new text to store.  ``proposal['proposal_type'] == 'new_entity'``
        → sets ``draft_entry``; anything else → sets ``proposed_entry``.
    """
    if proposal.get('proposal_type') == PROPOSAL_TYPE_NEW_ENTITY:
        proposal['draft_entry'] = text
    else:
        proposal['proposed_entry'] = text


def update_status(proposal, status_value):
    """Update the status field of a proposal (in place).

    Parameters
    ----------
    proposal : dict
    status_value : str
        One of the :data:`~kanka_wiki_updater.sync.sync_events.REVIEW_STATUSES`
        request statuses (``'approved_all'``,
        ``'approved_synopsis_only'``, ``'rejected'``).  The approval statuses
        map to the stored value ``'applied'``; ``'rejected'`` maps to
        ``'rejected'``.

    Returns
    -------
    str | None
        The *new* status string (e.g. ``'applied'``), or ``None`` if the
        input was invalid.
    """
    if status_value not in REVIEW_STATUSES:
        return None

    proposal['status'] = PROPOSAL_STATUS_REJECTED if status_value == REVIEW_STATUS_REJECTED else PROPOSAL_STATUS_APPLIED
    return proposal['status']


# ---------------------------------------------------------------------------
# Relation CRUD helpers
# ---------------------------------------------------------------------------


def add_relation_change(proposal, action, target_name, relation='', attitude='', reason='', owner_name=''):
    """Add a new relation change to the proposal's ``relation_changes`` list.

    Parameters
    ----------
    proposal : dict
        The proposal to mutate (in place).
    action : str
        One of ``'create'``, ``'update'``, or ``'delete'``.
    target_name : str
        The name of the entity this relation targets.
    relation : str
        The Kanka relation type (e.g. ``'ally'``, ``'enemy'``).
    attitude : str
        Optional attitude descriptor.
    reason : str
        Optional reason for the change.
    owner_name : str
        Optional name of the entity that owns this relation. When absent,
        defaults to the proposal's entity (the one being updated).

    Returns
    -------
    dict
        The newly-created relation-change dict (for inspection by callers).
    """
    if 'relation_changes' not in proposal:
        proposal['relation_changes'] = []
    entry = {
        'action': action,
        'target_name': target_name,
        'relation': relation,
        'attitude': attitude,
        'reason': reason,
        'owner_name': owner_name,
    }
    proposal['relation_changes'].append(entry)
    return entry


def delete_relation_change(proposal, target_name):
    """Remove a relation change by *target_name* from the proposal (in place).

    Returns
    -------
    bool
        ``True`` if a matching entry was found and removed; ``False`` otherwise.
    """
    rels = proposal.get('relation_changes', [])
    for i, rc in enumerate(rels):
        if rc.get('target_name') == target_name:
            rels.pop(i)
            return True
    return False


def update_relation_change(proposal, target_name, **fields):
    """Update fields on an existing relation change identified by *target_name*.

    Parameters
    ----------
    proposal : dict
        The proposal to mutate (in place).
    target_name : str
        The name of the entity whose relation entry to update.
    **fields
        Key-value pairs to set.  Supported keys include ``relation``,
        ``attitude``, ``reason``, ``target_name`` (rename),
        ``owner_name`` (for cross-entity relations / reciprocals), and
        ``target_entity_id`` (Kanka entity ID from datalist selection).

    Returns
    -------
    dict | None
        The updated relation-change dict, or ``None`` if no matching entry was
        found.
    """
    rels = proposal.get('relation_changes', [])
    for rc in rels:
        if rc.get('target_name') == target_name:
            rc.update(fields)
            return rc
    return None


def add_known_relation_type(label: str) -> bool:
    """Approve a new relation type and persist it.

    Parameters
    ----------
    label : str
        The relation type label to approve.

    Returns
    -------
    bool
        True if the type was added, False if empty/invalid.
    """
    if not label or not label.strip():
        return False
    _get_tracker().add_type(label.strip())
    _get_tracker().save()
    return True
