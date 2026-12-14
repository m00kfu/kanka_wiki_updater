#!/usr/bin/env python3
"""Web-based review UI for Kanka Wiki Updater.

Launch with: python -m kanka_wiki_updater.review.web

Serves a single-page web app at http://127.0.0.1:5555 that reads and writes
the state database — the same data used by review.py. Both can coexist
without conflict; they just need to agree on the proposal schema.
"""

import contextlib
import json
import os
import sys
import threading
import time
from collections import deque
from pathlib import Path

_DEBUG = bool(os.environ.get('KANKA_DEBUG'))


def _debug(*args):
    if _DEBUG:
        print('[DEBUG]', *args, file=sys.stderr)


if __name__ == '__main__' and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flask import Flask, jsonify, render_template, request  # noqa: E402

try:
    from ..core import config as pkg_config
    from ..core import db as _db
    from ..core import state as _state
except ImportError:
    from kanka_wiki_updater.core import config as pkg_config
    from kanka_wiki_updater.core import db as _db
    from kanka_wiki_updater.core import state as _state

# Backend modules — thin routes call these for all business logic.
# EVENT_SYNC_* below are explicit re-exports: the SSE schema contract asserted by tests.
try:
    from .. import queue_manager
    from ..cli import revert as revert_core
    from ..core import entity_match
    from ..sync import sync_engine, sync_orchestrator, synopsis_generator
    from ..sync.sync_events import (
        ENTITY_STATUSES as ENTITY_STATUSES,
    )
    from ..sync.sync_events import (
        EVENT_ENTITY_PROGRESS,
        EVENT_PROPOSAL_PUSHED,
        EVENT_STATUS_CHANGE,
        PROPOSAL_STATUS_PENDING,
        PROPOSAL_TYPE_NEW_ENTITY,
        PROPOSAL_TYPE_UPDATE,
    )
    from ..sync.sync_events import (
        EVENT_SYNC_COMPLETE as EVENT_SYNC_COMPLETE,
    )
    from ..sync.sync_events import (
        EVENT_SYNC_START as EVENT_SYNC_START,
    )
except ImportError:
    from kanka_wiki_updater.cli import revert as revert_core
    from kanka_wiki_updater.core import entity_match
    from kanka_wiki_updater.review import queue_manager
    from kanka_wiki_updater.sync import sync_engine, sync_orchestrator, synopsis_generator
    from kanka_wiki_updater.sync.sync_events import (
        ENTITY_STATUSES as ENTITY_STATUSES,
    )
    from kanka_wiki_updater.sync.sync_events import (
        EVENT_ENTITY_PROGRESS,
        EVENT_PROPOSAL_PUSHED,
        EVENT_STATUS_CHANGE,
        PROPOSAL_STATUS_PENDING,
        PROPOSAL_TYPE_NEW_ENTITY,
        PROPOSAL_TYPE_UPDATE,
    )
    from kanka_wiki_updater.sync.sync_events import (
        EVENT_SYNC_COMPLETE as EVENT_SYNC_COMPLETE,
    )
    from kanka_wiki_updater.sync.sync_events import (
        EVENT_SYNC_START as EVENT_SYNC_START,
    )

# KankaClient imported at module level so tests can mock it directly.
# (sync_engine also imports it, but mocking review_web is more convenient.)
try:
    from ..core.kanka_client import KankaClient
except ImportError:
    from kanka_wiki_updater.core.kanka_client import KankaClient

_sync_lock = threading.Lock()

# Shared entity-index cache for the apply paths (update_status / sync_proposal).
# Rebuilding the full index (paginated fetches across all four entity kinds) costs
# several paced requests and dominated batch-approve time when every proposal
# rebuilt it. All access happens under _sync_lock (every apply/revert path
# holds it). Staleness is bounded by ENTITY_INDEX_CACHE_TTL; reverts invalidate
# immediately, and entities created during review are inserted into the cache
# so later proposals resolve them as relation targets.
ENTITY_INDEX_CACHE_TTL = 300.0
_entity_index_cache = None  # (index_dict, name_map, built_at) or None


def _invalidate_entity_index():
    """Drop the shared entity-index cache (call after Kanka entity changes)."""
    global _entity_index_cache
    _entity_index_cache = None


def _shared_entity_index(client):
    """Return ``(index, name_map)``, rebuilding only when missing or stale.

    The tuple form is what ``core.entity_match.get_or_build_index`` accepts,
    so ``apply_proposal`` uses it directly without a fresh build. Mutating the
    returned ``index``/``name_map`` mutates the cache (used for insert-on-create).
    """
    global _entity_index_cache
    now = time.monotonic()
    if _entity_index_cache is None or (now - _entity_index_cache[2]) > ENTITY_INDEX_CACHE_TTL:
        index = entity_match.build_entity_index(client)
        name_map = entity_match.build_name_map(index)
        _entity_index_cache = (index, name_map, now)
        _debug(f'built shared entity index with {len(index)} entities')
    return _entity_index_cache[0], _entity_index_cache[1]


def _register_created_entity(proposal, index_cache):
    """Add a freshly created entity to the shared index cache so later
    proposals in the same batch can resolve it as a relation target.

    This is the insert-on-create mechanism that replaces per-proposal index
    rebuilds; without it, relations pointing at entities created earlier in
    the batch would not resolve until the cache expires.
    """
    index, name_map = index_cache
    name = (proposal.get('entity_name') or '').strip()
    if not name:
        return
    try:
        eid = int(proposal.get('created_entity_id'))
    except (TypeError, ValueError):
        return  # no readable entity_id — nothing to register
    index[eid] = {
        'kind': proposal.get('created_kind') or 'character',
        'local_id': proposal.get('created_local_id'),
        'name': name,
        'entry': proposal.get('draft_entry', '') or '',
        'relations': [],
    }
    name_map[name.lower()] = eid
    _debug(f'registered created entity {name!r} (eid={eid}) in shared index')


def _revert_identity(entry):
    """Stable identity of the entity a batch entry touches: (kind, local_id).

    Used for journal-revert conflict detection. Entries without a local id
    (old batches) fall back to the entity name.
    """
    kind = entry.get('entity_kind') or entry.get('created_kind') or entry.get('suggested_type')
    lid = entry.get('entity_local_id') or entry.get('created_local_id')
    if lid is None:
        lid = f'name:{entry.get("entity_name")}'
    return (kind, str(lid))


# Web-specific SSE frame buffers: job_id -> deque of serialized SSE frames.
# All job lifecycle state (status, progress, cancellation, errors) lives in
# the sync_orchestrator job registry — the web layer keeps only what is
# web-specific.  Mutations happen under _sync_lock (shared with the
# apply/revert paths above).
_sync_buffers: dict[str, deque] = {}


def _prune_sync_buffers():
    """Drop SSE buffers whose job no longer exists in the orchestrator registry.

    Called when new jobs are attached and on status polls so evicted jobs
    don't leak buffers in the long-running web process.
    """
    known = {j['job_id'] for j in sync_orchestrator.list_jobs()}
    with _sync_lock:
        for jid in [jid for jid in _sync_buffers if jid not in known]:
            del _sync_buffers[jid]


# SSE idle timeout in seconds — if no data arrives within this window, the
# generator terminates and sends ``event: end`` so clients can reconnect.
_SSE_IDLE_TIMEOUT = int(os.environ.get('SSE_IDLE_TIMEOUT', 15))


# ── SSE helpers ─────────────────────────────────────────────────────────────


def _emit_sse(event_type, data):
    """Serialize a typed event to SSE format.

    Returns ``event: <type>\\ndata: <json>\\n\\n``.
    """
    return f'event: {event_type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n'


# ── SSE callback emitter ────────────────────────────────────────────────────


class _SSECallbackEmitter:
    """Wraps per-job SSE infrastructure for structured callback emission.

    Each sync job gets its own emitter instance. The emitter appends typed
    SSE frames to the job's output buffer so the SSE generator can stream
    them to connected clients.
    """

    __slots__ = ('job_id',)

    def __init__(self, job_id):
        self.job_id = job_id

    # -- helpers -----------------------------------------------------------

    def _append(self, event_type, data):
        """Append a single SSE frame to the job's buffer (under lock)."""
        if self.job_id is None:
            return  # emitter created before its job record exists
        frame = f'event: {event_type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n'
        with _sync_lock:
            _sync_buffers.setdefault(self.job_id, deque(maxlen=500)).append(frame)

    # -- public API --------------------------------------------------------

    def emit(self, event_type, data):
        """Emit a typed SSE event to the job's buffer."""
        self._append(event_type, data)

    def entity_progress(self, status, **extra):
        """Emit an entity_progress event with *status* and optional fields."""
        payload = {'status': status}
        payload.update(extra)
        self._append(EVENT_ENTITY_PROGRESS, payload)

    def proposal_pushed(self, data):
        """Emit a proposal_pushed event (for new or updated proposals)."""
        self._append(EVENT_PROPOSAL_PUSHED, data)

    def status_change(self, status):
        """Emit a top-level status_change event."""
        self._append(EVENT_STATUS_CHANGE, {'status': status})


# ── App factory ─────────────────────────────────────────────────────────────


def create_app():
    """Create and configure the Flask application."""
    _db.init_db()  # ensure tables exist before any route runs
    _here = os.path.dirname(os.path.abspath(__file__))
    app = Flask(__name__, template_folder='templates', static_folder=os.path.join(_here, 'static'))

    @app.route('/')
    def index():
        data = queue_manager.load_queue()
        return render_template(
            'index.html', PROPOSALS=data['proposals'], KANKA_CAMPAIGN_ID=pkg_config.KANKA_CAMPAIGN_ID
        )

    @app.route('/api/proposals')
    def get_proposals():
        data = queue_manager.load_queue()
        queue = data['proposals']
        status_filter = request.args.get('status')
        type_filter = request.args.get('type')

        if status_filter:
            queue = [p for p in queue if p.get('status') == status_filter]
        if type_filter:
            queue = [p for p in queue if p.get('proposal_type') == type_filter]

        return jsonify(queue)

    @app.route('/api/proposals/<int:index>/status', methods=['POST'])
    def update_status(index):
        data = queue_manager.load_queue()
        queue = data['proposals']
        if index >= len(queue):
            return jsonify({'error': 'Proposal not found'}), 404

        body = request.get_json()
        status_value = body.get('status')
        valid_statuses = ('approved_all', 'approved_synopsis_only', 'rejected')
        if status_value not in valid_statuses:
            return jsonify({'error': f'Invalid status. Must be one of {valid_statuses}'}), 400

        sync_result = None
        if status_value in ('approved_all', 'approved_synopsis_only'):
            with _sync_lock:
                client = KankaClient()
                index_cache = _shared_entity_index(client)
                sync_result = sync_engine.apply_proposal(
                    client,
                    queue[index],
                    index_cache,
                    apply_relations=(status_value == 'approved_all'),
                )
                # Created entities must resolve as relation targets for later
                # proposals in the batch — register them in the shared index
                # (even on partial failure: the entity exists in Kanka).
                if queue[index].get('created_entity_id'):
                    _register_created_entity(queue[index], index_cache)
            # apply_proposal mutated this dict in place (created_local_id,
            # relation_results, ...). The reload below fetches a fresh copy
            # from SQLite, so carry those mutations over — otherwise the
            # revert tooling loses the very data it needs to undo the apply.
            applied = queue[index]
            data = queue_manager.load_queue()
            queue = data['proposals']
            proposal = queue[index]
            for key in ('created_local_id', 'created_kind', 'created_entity_id', 'relation_results'):
                if key in applied:
                    proposal[key] = applied[key]
            if not sync_result['ok']:
                # Persist partial mutations (e.g. created_* from a successful
                # entity creation whose relations then failed) so a later
                # revert can still undo them. Status stays unchanged.
                _state.save_queue(data)
                return jsonify(
                    {
                        'proposal': proposal,
                        'ok': False,
                        'sync_error': True,
                        'sync_message': sync_result['message'],
                    }
                ), 409

        queue_manager.update_status(queue, index, status_value)
        if sync_result and sync_result.get('ok'):
            _state.log_applied_batch([queue[index]])
        _state.save_queue(data)
        result = {'proposal': queue[index], 'ok': True}
        if sync_result:
            result['sync'] = sync_result
        return jsonify(result)

    @app.route('/api/proposals/<int:index>/edit', methods=['POST'])
    def edit_proposal(index):
        data = queue_manager.load_queue()
        queue = data['proposals']
        if index >= len(queue):
            return jsonify({'error': 'Proposal not found'}), 404

        body = request.get_json()
        entry_text = body.get('entry', '')
        proposal = queue[index]

        queue_manager.edit_proposal_text(queue, index, entry_text, proposal['proposal_type'])
        # Non-empty hand-entered text means the proposal now has content, so
        # any stale ``_llm_error`` flag (LLM-failure stubs) is cleared — the
        # apply guard would otherwise keep rejecting it.
        if entry_text.strip():
            proposal.pop('_llm_error', None)
        _state.save_queue(data)
        return jsonify({'proposal': queue[index], 'ok': True})

    @app.route('/api/proposals/<int:index>/relation', methods=['POST'])
    def update_relation(index):
        data = queue_manager.load_queue()
        queue = data['proposals']
        if index >= len(queue):
            return jsonify({'error': 'Proposal not found'}), 404

        body = request.get_json()
        action = (body.get('action') or '').strip().lower()
        target_name = body.get('target_name', '')

        if action == 'create':
            queue_manager.add_relation_change(
                queue,
                index,
                action,
                target_name,
                relation=body.get('relation', ''),
                attitude=body.get('attitude', ''),
                reason=body.get('reason', ''),
                owner_name=body.get('owner_name', ''),
            )

        elif action == 'delete':
            if not queue_manager.delete_relation_change(queue, index, target_name):
                return jsonify({'error': f"No relation to '{target_name}' found"}), 404

        elif action == 'update':
            update_fields = {
                'relation': body.get('relation', ''),
                'attitude': body.get('attitude', ''),
                'reason': body.get('reason', ''),
            }
            new_target_name = body.get('target_name')
            if new_target_name is not None and new_target_name != target_name:
                update_fields['target_name'] = new_target_name
            new_entity_id = body.get('target_entity_id')
            if new_entity_id is not None:
                update_fields['target_entity_id'] = new_entity_id

            if queue_manager.update_relation_change(queue, index, target_name, **update_fields) is None:
                return jsonify({'error': f"No relation to '{target_name}' found"}), 404

        else:
            return jsonify({'error': f'Invalid action: {action}'}), 400

        _state.save_queue(data)
        return jsonify({'proposal': queue[index], 'ok': True})

    @app.route('/api/proposals/<int:index>/sync', methods=['POST'])
    def sync_proposal(index):
        """Sync a single proposal to Kanka.io. Used before marking as applied."""
        data = queue_manager.load_queue()
        queue = data['proposals']
        if index >= len(queue):
            return jsonify({'error': 'Proposal not found'}), 404

        with _sync_lock:
            client = KankaClient()
            index_cache = _shared_entity_index(client)
            sync_result = sync_engine.apply_proposal(client, queue[index], index_cache)
            if queue[index].get('created_entity_id'):
                _register_created_entity(queue[index], index_cache)

        result = {
            'ok': sync_result['ok'],
            'message': sync_result['message'],
            'warnings': sync_result.get('warnings', []),
            'proposal': queue[index],
        }
        if sync_result.get('ok'):
            # Record the batch so the change is revertable (this route used
            # to apply changes without logging a batch at all).
            _state.log_applied_batch([queue[index]])
        # Mark as applied after successful sync; caller should also update local state via /status
        _state.save_queue(data)
        return jsonify(result)

    # ── Journal revert API ──────────────────────────────────

    @app.route('/api/revert/journals')
    def revert_journals():
        """Per-journal summary of unreverted applied changes (Sync tab).

        Each journal: title, change/batch counts, entity names, first/last
        applied timestamps, and ``conflicts`` -- entities that another journal
        touched in a batch NEWER than this journal's oldest batch touching them
        (reverting this journal would roll those entities back over the newer
        changes). Reverting a journal with conflicts is non-LIFO; the UI warns
        but does not block.
        """
        groups = revert_core.collect_journal_batches()
        touched = {}
        for key, g in groups.items():
            per_group = {}
            for e in g['entries']:
                ident = _revert_identity(e)
                per_group[ident] = e.get('entity_name') or ident[1]
            touched[key] = per_group
        # Every unreverted touch as (journal_key, run_id). Conflict rule
        # (first-touch recency): journal K conflicts on entity X only if some
        # other journal touched X in a batch newer than K's OLDEST batch
        # touching X. The old "any other journal touched X" rule fired on every
        # shared entity -- including on the most recently applied journal.
        # run_id is an ISO-8601 UTC timestamp, so string compare is
        # chronological.
        touches = {}
        for key, g in groups.items():
            for run_id, ents in g['batch_entries']:
                for e in ents:
                    touches.setdefault(_revert_identity(e), []).append((key, run_id))
        journals = []
        for key, g in groups.items():
            mine = touched.get(key, {})
            conflicts = []
            for ident, name in sorted(mine.items()):
                pairs = touches.get(ident, [])
                my_first = min(run_id for jk, run_id in pairs if jk == key)
                if any(run_id > my_first for jk, run_id in pairs if jk != key):
                    conflicts.append({'kind': ident[0], 'local_id': ident[1], 'name': name})
            journals.append(
                {
                    'journal_key': g['journal_key'],
                    'journal_id': g['journal_id'],
                    'title': g['title'],
                    'change_count': g['change_count'],
                    'batch_count': len(g['batches']),
                    'entity_names': sorted({e.get('entity_name') for e in g['entries'] if e.get('entity_name')}),
                    'first_applied': g['first_applied'],
                    'last_applied': g['last_applied'],
                    'conflicts': conflicts,
                }
            )
        return jsonify({'journals': journals})

    @app.route('/api/revert/journal', methods=['POST'])
    def revert_journal_route():
        """Revert every unreverted change from one journal, delete its queue
        proposals, and un-mark it as processed so the next sync regenerates
        fresh proposals (revert_journal does all three)."""
        body = request.get_json(silent=True) or {}
        journal_key = body.get('journal_key')
        if not journal_key:
            return jsonify({'error': 'journal_key is required'}), 400

        with _sync_lock:
            if not revert_core.collect_journal_batches(journal_key):
                return jsonify({'error': f'No unreverted changes found for journal "{journal_key}"'}), 404
            client = KankaClient()
            result = revert_core.revert_journal(journal_key, client, collect=True)
            # Reverted entities may have been deleted or rolled back — the
            # cached index must not keep resolving them.
            _invalidate_entity_index()
        result['warnings'] = [m for r in result['results'] for m in r['messages'] if m.startswith('!')]
        return jsonify(result)

    # ── Known relation types API ────────────────────────────────

    # ── Entity autocomplete API ───────────────────────────────

    @app.route('/api/entities')
    def get_entities():
        """Return all known entities (characters, locations, organisations, creatures) for datalist autocomplete."""
        client = KankaClient()
        types_map = {
            'characters': client.get_characters,
            'locations': client.get_locations,
            'organisations': client.get_organizations,
            'creatures': client.get_creatures,
        }
        entities = []
        for etype, fetch_fn in types_map.items():
            try:
                items = fetch_fn()
                for item in items or []:
                    entities.append({'id': item.get('id'), 'name': item.get('name', '')})
            except Exception as exc:
                # Skip this type on failure — don't block others
                print(f'[ENTITIES] Skipping {etype}: {exc}', file=sys.stderr, flush=True)
        return jsonify({'entities': entities})

    @app.route('/api/known-relation-types')
    def get_known_types():
        """Return known relation types sorted by frequency."""
        tracker = queue_manager.get_tracker()
        return jsonify(
            {
                'types': tracker.get_sorted_labels(),
                'counts': dict(tracker.known_types),
            }
        )

    @app.route('/api/known-relation-types', methods=['POST'])
    def add_known_type():
        """Approve a new relation type."""
        data = request.get_json()
        label = (data.get('label') or '').strip()
        if not label:
            return jsonify({'error': 'No label provided'}), 400
        queue_manager.add_known_relation_type(label)
        return jsonify({'ok': True, 'type': label})

    @app.route('/api/proposals/<int:index>/regenerate', methods=['POST'])
    def regenerate_proposal_route(index):
        """Re-run a truncated update or new-entity proposal through the LLM with higher token limits."""
        try:
            data = queue_manager.load_queue()
        except Exception as e:
            print(f'[REGEN] ERROR loading queue: {e}', file=sys.stderr, flush=True)
            import traceback

            traceback.print_exc(file=sys.stderr)
            return jsonify({'error': str(e)}), 500
        queue = data['proposals']
        if index >= len(queue):
            return jsonify({'error': 'Proposal not found'}), 404

        proposal = queue[index]
        ptype = proposal.get('proposal_type', PROPOSAL_TYPE_UPDATE)
        if _DEBUG:
            _debug(
                'regenerate #{} type={} truncated={} entity_id={} journal_id={} source_journal={}'.format(
                    index,
                    ptype,
                    proposal.get('truncated'),
                    proposal.get('entity_id'),
                    proposal.get('_journal_id'),
                    proposal.get('source_journal'),
                )
            )

        force = request.args.get('force', '0').lower() in ('1', 'true')

        try:
            client = KankaClient()
        except Exception as e:
            return jsonify({'ok': False, 'error': f'Failed to initialize API client: {e}'}), 500

        tracker = queue_manager.get_tracker()
        result = synopsis_generator.regenerate_proposal(
            client,
            proposal,
            force=force,
            relation_tracker=tracker,
        )

        if not result['ok']:
            # Map error types to HTTP status codes (mirrors original route)
            err = result['error'].lower()
            if 'no meaningful change' in err or 'llm no longer suggests' in err:
                code = 409
            elif 'lacks' in err or 'cannot fetch' in err or 'cannot contact' in err:
                code = 400
            elif 'not found' in err:
                code = 404
            else:
                code = 500
            return jsonify({'ok': False, 'error': result['error']}), code

        # Merge the new proposal into the existing queue entry.  A successful
        # regeneration means content now exists, so any stale ``_llm_error``
        # flag (LLM-failure stubs carry one) is cleared — otherwise the apply
        # guard would block the regenerated proposal and the UI would keep
        # showing the error banner.
        queue[index].pop('_llm_error', None)
        if ptype == PROPOSAL_TYPE_NEW_ENTITY:
            queue[index]['draft_entry'] = result['proposed_entry']
            queue[index]['reason'] = result.get('change_summary', '')
            queue[index]['uncertain'] = result.get('uncertain', [])
            queue[index]['truncated'] = result.get('truncated', False)
        else:
            queue[index]['proposed_entry'] = result['proposed_entry']
            queue[index]['change_summary'] = result.get('change_summary', '')
            queue[index]['relation_changes'] = result.get('relation_changes', [])
            queue[index]['uncertain'] = result.get('uncertain', [])
            queue[index]['truncated'] = False

        _state.save_queue(data)
        return jsonify({'ok': True, 'proposal': queue[index]})

    # ── Tree state API ───────────────────────────────────────

    @app.route('/api/tree-state')
    def get_tree_state():
        """Return the full _tree_state object including per-tab expand arrays and selected IDs."""
        data = queue_manager.load_queue()
        ts = data.get('_tree_state', {})
        return jsonify({'per_tab': ts.get('per_tab', {})})

    @app.route('/api/tree-state', methods=['POST'])
    def update_tree_state():
        """Accept partial updates — only the fields present in the request body are merged."""
        data = queue_manager.load_queue()
        if '_tree_state' not in data:
            data['_tree_state'] = {'per_tab': {}}
        body = request.get_json() or {}
        # Merge per-tab state (only the tab key present)
        if 'per_tab' in body and isinstance(body['per_tab'], dict):
            ts = data['_tree_state'].setdefault('per_tab', {})
            for tab, val in body['per_tab'].items():
                if tab in ('new', 'reviewed', 'sync'):
                    if not isinstance(ts.get(tab), dict):
                        ts[tab] = {}
                    if 'expanded' in val:
                        ts[tab]['expanded'] = val['expanded']
                    if 'selected_id' in val:
                        ts[tab]['selected_id'] = val['selected_id']
        _state.save_queue(data)
        return jsonify({'ok': True})

    @app.route('/api/sync/run', methods=['POST'])
    def run_sync():
        """Start a sync pipeline run in-process (no subprocess).

        Registers the job with the sync orchestrator via the two-phase API
        (create -> attach SSE buffer -> start) so lifecycle state, entity
        progress, and cancellation live in the orchestrator's job registry;
        the web layer keeps only the SSE frame buffer.  The SSE generator at
        ``/api/sync/output`` streams typed events to connected clients.
        """
        # Single-active-sync guard: the frontend also guards client-side, but
        # two tabs (or a stale page) could race a second start through here.
        if any(j['status'] == 'running' for j in sync_orchestrator.list_jobs()):
            return jsonify({'error': 'A sync job is already running'}), 409

        _prune_sync_buffers()

        # Per-run identifier recorded on per-entity sync outcomes
        import datetime as _dt

        run_id = _dt.datetime.now(_dt.timezone.utc).isoformat()

        job_id = sync_orchestrator.create_job()
        emitter = _SSECallbackEmitter(job_id)

        def on_entity_started(entity_name, journal_name):
            key = (journal_name, entity_name)
            sync_orchestrator.set_entity_status(job_id, key, 'processing', _processed=True)
            emitter.entity_progress('processing', name=entity_name, journal_name=journal_name)

        def on_journal_entities_discovered(journal_name, entity_names):
            for name in entity_names:
                sync_orchestrator.set_entity_status(job_id, (journal_name, name), 'pending')
                emitter.entity_progress('pending', name=name, journal_name=journal_name)

        def on_llm_result(entity_name, journal_name, ok, data):
            key = (journal_name, entity_name)

            if isinstance(data, dict) and data.get('_no_proposal'):
                status = 'skipped'
                error_msg = None
            elif not ok:
                status = 'error'
                error_msg = (data.get('_llm_error') or str(data)) if data else 'LLM call failed'
            else:
                status = 'done'
                error_msg = None

            sync_orchestrator.set_entity_status(job_id, key, status, error_message=error_msg)
            # Persist the outcome so the Sync tab can offer regeneration of
            # skipped entities even after a page reload.
            _state.record_entity_result(journal_name, entity_name, status, error_message=error_msg, run_id=run_id)
            emitter.entity_progress(
                status,
                name=entity_name,
                journal_name=journal_name,
                error_message=error_msg,
            )

        def on_proposal_queued(proposal):
            emitter.proposal_pushed(
                {
                    'type': proposal.get('proposal_type', PROPOSAL_TYPE_UPDATE),
                    'name': proposal.get('entity_name', ''),
                    'kind': proposal.get('entity_kind', ''),
                    'suggested_type': proposal.get('suggested_type', ''),
                    'status': PROPOSAL_STATUS_PENDING,
                    'journal': proposal.get('source_journal', ''),
                }
            )

        def on_new_entity_suggestion(suggestion, journal_name):
            # New entities are "done" as soon as they're queued — no LLM
            # synopsis step like existing entities.  Mark them done here so
            # the UI shows ✓ immediately instead of waiting for the journal
            # to finish processing all its other entities.
            sync_orchestrator.set_entity_status(
                job_id, (journal_name, suggestion.get('entity_name', '')), 'done', _new_entity_queued=True
            )
            emitter.proposal_pushed(
                {
                    'type': suggestion.get('proposal_type', PROPOSAL_TYPE_NEW_ENTITY),
                    'name': suggestion.get('entity_name', ''),
                    'kind': suggestion.get('entity_kind', ''),
                    'suggested_type': suggestion.get('suggested_type', ''),
                    'status': PROPOSAL_STATUS_PENDING,
                    'journal': journal_name,
                }
            )

        def on_journal_completed(journal_name, entities_processed, suggestions_count):
            progress = sync_orchestrator.get_entity_progress(job_id) or {}
            keys_to_done = [
                key
                for key in list(progress.keys())
                if key[0] == journal_name and progress[key]['status'] in ('pending', 'processing')
            ]
            for key in keys_to_done:
                sync_orchestrator.set_entity_status(job_id, key, 'done')
                emitter.entity_progress('done', name=key[1], journal_name=journal_name)
            emitter.entity_progress(
                'journal_complete',
                journal_name=journal_name,
                entities_processed=entities_processed,
                suggestions_count=suggestions_count,
            )

        def on_sync_started(total_journals, total_entities_estimate):
            emitter.status_change('running')

        def on_sync_completed(total_proposals, total_new_entities):
            """No-op: terminal job status is owned by the orchestrator."""

        callbacks = {
            'entity_started': on_entity_started,
            'llm_result': on_llm_result,
            'proposal_queued': on_proposal_queued,
            'new_entity_suggestion': on_new_entity_suggestion,
            'journal_completed': on_journal_completed,
            'sync_started': on_sync_started,
            'journal_entities_discovered': on_journal_entities_discovered,
            'sync_completed': on_sync_completed,
        }

        def _run_body(cancel_event):
            # Import here to avoid circular imports at module level
            from kanka_wiki_updater.sync.ingest_journal import run_ingest

            client = KankaClient()
            run_ingest(
                client=client,
                callbacks=callbacks,
                limit=pkg_config.JOURNAL_BATCH_LIMIT,
                cancelled_event=cancel_event,
            )

        # Attach the SSE buffer BEFORE starting the worker thread so no early
        # frames are lost, then start the orchestrator job.
        with _sync_lock:
            _sync_buffers[job_id] = deque(maxlen=500)
        # ValueError: cancelled between create and start — job stays 'cancelled'.
        with contextlib.suppress(ValueError):
            sync_orchestrator.start_job(job_id, _run_body)
        return jsonify({'job_id': job_id, 'status': 'running'})

    @app.route('/api/sync/output')
    def sync_output():
        """SSE endpoint that streams structured progress events.

        The generator drains the job's buffer and polls the orchestrator for
        status.  If no frames arrive within ``_SSE_IDLE_TIMEOUT`` seconds, or
        if the job reaches a terminal state (completed / error / cancelled),
        the stream terminates with an ``event: end`` frame so clients can
        reconnect.  A client disconnect does NOT cancel the job — the stream
        simply closes; a reconnecting client resumes from the buffer plus
        progress replay.
        """
        job_id = request.args.get('job_id')
        status_info = sync_orchestrator.get_job_status(job_id) if job_id else None
        if status_info is None:
            from flask import Response

            return Response('Job not found', status=404, mimetype='text/plain')

        # If the job is already in a terminal state, do NOT start an SSE stream.
        # Returning a non-SSE response causes EventSource to fail the connection
        # and set readyState to CLOSED — permanently halting future reconnect
        # attempts that would otherwise create an infinite GET loop.
        if status_info['status'] in ('completed', 'error', 'cancelled'):
            from flask import Response

            return Response(
                'Sync job already ' + status_info['status'],
                status=404,
                mimetype='text/plain',
            )

        buffer = _sync_buffers.setdefault(job_id, deque(maxlen=500))

        def generate():
            idle_start = time.time()
            seen_progress_keys = set()  # track which progress keys already emitted
            while True:
                # Drain any buffered SSE lines from _SSECallbackEmitter.
                # Lines are already properly formatted SSE frames
                # ('event: <type>\ndata: {...}\n\n') — yield them directly
                # so the frontend receives typed events (entity_progress,
                # status_change, etc.) instead of double-wrapped message events.
                while buffer:
                    line = buffer.popleft()
                    yield line
                    idle_start = time.time()  # reset on data

                # Also emit any entity progress entries that haven't been sent yet.
                # This handles cases where set_entity_status was called directly
                # (e.g. in tests) rather than through the emitter.
                prog = sync_orchestrator.get_entity_progress(job_id) or {}
                for key, entry in list(prog.items()):
                    if key not in seen_progress_keys:
                        yield f'event: {EVENT_ENTITY_PROGRESS}\ndata: {json.dumps(entry, ensure_ascii=False)}\n\n'
                        seen_progress_keys.add(key)
                        idle_start = time.time()

                st = sync_orchestrator.get_job_status(job_id)
                status = st['status'] if st is not None else 'cancelled'
                if status in ('completed', 'error', 'cancelled'):
                    # Drain any remaining buffered events (e.g. final
                    # entity completion or journal-complete events) before
                    # closing the stream so the frontend sees them.
                    while buffer:
                        line = buffer.popleft()
                        yield line
                    yield f'event: status_change\ndata: {json.dumps({"status": status})}\n\n'
                    end_payload = {'status': status, 'reason': 'job_finished'}
                    if st and st.get('error'):
                        end_payload['error'] = st['error']
                    yield 'event: end\ndata: ' + json.dumps(end_payload) + '\n\n'
                    return
                if time.time() - idle_start > _SSE_IDLE_TIMEOUT:
                    # Idle timeout — the job may still be running (e.g. a
                    # long LLM call emits no events).  Carry the current
                    # status so the client can reconnect instead of
                    # treating this as completion.
                    yield ('event: end\ndata: ' + json.dumps({'status': status, 'reason': 'idle_timeout'}) + '\n\n')
                    return

                time.sleep(0.2)  # poll interval

        from flask import Response

        return Response(generate(), mimetype='text/event-stream')

    @app.route('/api/sync/cancel', methods=['POST'])
    def cancel_sync():
        """Cancel a running sync job.

        Delegates to the orchestrator, which sets the job's own cancel event
        — ``run_ingest`` checks it between journals and entities, so ingest
        stops at the next checkpoint (in-flight work completes).
        """
        job_id = request.args.get('job_id')
        if not job_id:
            return jsonify({'ok': False, 'error': 'Job not found'}), 404
        if not sync_orchestrator.cancel_sync(job_id):
            return jsonify({'ok': False, 'error': 'Job not found'}), 404
        return jsonify({'ok': True, 'job_id': job_id})

    @app.route('/api/sync/status')
    def sync_status():
        _prune_sync_buffers()
        jobs = []
        for j in sync_orchestrator.list_jobs():
            with _sync_lock:
                output_lines_count = len(_sync_buffers.get(j['job_id'], ()))
            jobs.append(
                {
                    'job_id': j['job_id'],
                    'status': j['status'],
                    'output_lines_count': output_lines_count,
                    'started_at': j.get('started_at'),
                    'finished_at': j.get('finished_at'),
                    'error': j.get('error'),
                }
            )
        # Only actually-running jobs count as active. Completed/errored/
        # cancelled jobs stay in the registry for the UI's history, but must
        # not report active — callers like the batch-approve guard would block
        # forever after the first sync of the server session.
        return jsonify({'active': any(j['status'] == 'running' for j in jobs), 'jobs': jobs})

    @app.route('/api/sync/retry-journal', methods=['POST'])
    def retry_journal():
        """Re-run a single journal entry through the sync pipeline.

        Useful when an entity in that journal had an error — runs only
        that journal (bypasses the processed-journal filter) so the user
        can fix transient LLM/API failures without re-running everything.

        Like :func:`run_sync`, the job is registered with the sync
        orchestrator (two-phase) so status, progress, and cancellation are
        uniform across job types.
        """
        body = request.get_json()
        journal_name = (body or {}).get('journal', '').strip()
        if not journal_name:
            return jsonify({'error': 'Missing journal name'}), 400

        # Single-active-sync guard (same rationale as run_sync).
        if any(j['status'] == 'running' for j in sync_orchestrator.list_jobs()):
            return jsonify({'error': 'A sync job is already running'}), 409

        _prune_sync_buffers()

        # Per-run identifier recorded on per-entity sync outcomes
        import datetime as _dt

        run_id = _dt.datetime.now(_dt.timezone.utc).isoformat()

        job_id = sync_orchestrator.create_job(id_prefix='retry')
        emitter = _SSECallbackEmitter(job_id)

        def on_entity_started(entity_name, journal_name_):
            key = (journal_name_, entity_name)
            sync_orchestrator.set_entity_status(job_id, key, 'processing', _processed=True)
            emitter.entity_progress('processing', name=entity_name, journal_name=journal_name_)

        def on_llm_result(entity_name, journal_name_, ok, data):
            key = (journal_name_, entity_name)
            if isinstance(data, dict) and data.get('_no_proposal'):
                status = 'skipped'
                error_msg = None
            elif not ok:
                status = 'error'
                error_msg = (data.get('_llm_error') or str(data)) if data else 'LLM call failed'
            else:
                status = 'done'
                error_msg = None
            sync_orchestrator.set_entity_status(job_id, key, status, error_message=error_msg)
            # Persist the outcome (see run_sync for rationale).
            _state.record_entity_result(journal_name_, entity_name, status, error_message=error_msg, run_id=run_id)
            emitter.entity_progress(
                status,
                name=entity_name,
                journal_name=journal_name_,
                error_message=error_msg,
            )

        def on_proposal_queued(proposal):
            emitter.proposal_pushed(
                {
                    'type': proposal.get('proposal_type', PROPOSAL_TYPE_UPDATE),
                    'name': proposal.get('entity_name', ''),
                    'kind': proposal.get('entity_kind', ''),
                    'suggested_type': proposal.get('suggested_type', ''),
                    'status': PROPOSAL_STATUS_PENDING,
                    'journal': journal_name,
                }
            )

        def on_new_entity_suggestion(suggestion, jn):
            sync_orchestrator.set_entity_status(
                job_id, (jn, suggestion.get('entity_name', '')), 'done', _new_entity_queued=True
            )
            emitter.proposal_pushed(
                {
                    'type': suggestion.get('proposal_type', PROPOSAL_TYPE_NEW_ENTITY),
                    'name': suggestion.get('entity_name', ''),
                    'kind': suggestion.get('entity_kind', ''),
                    'suggested_type': suggestion.get('suggested_type', ''),
                    'status': PROPOSAL_STATUS_PENDING,
                    'journal': jn,
                }
            )

        def on_journal_completed(jn, entities_processed, suggestions_count):
            progress = sync_orchestrator.get_entity_progress(job_id) or {}
            keys_to_done = [
                key
                for key in list(progress.keys())
                if key[0] == jn and progress[key]['status'] in ('pending', 'processing')
            ]
            for key in keys_to_done:
                sync_orchestrator.set_entity_status(job_id, key, 'done')
                emitter.entity_progress('done', name=key[1], journal_name=jn)

        callbacks = {
            'entity_started': on_entity_started,
            'llm_result': on_llm_result,
            'proposal_queued': on_proposal_queued,
            'new_entity_suggestion': on_new_entity_suggestion,
            'journal_completed': on_journal_completed,
            'sync_started': lambda total_journals, est: emitter.status_change('running'),
            'sync_completed': lambda tp, tne: None,
            'journal_entities_discovered': lambda jn, names: None,
        }

        def _retry_body(cancel_event):
            client = KankaClient()
            # Import here to avoid circular imports at module level
            from kanka_wiki_updater.sync.ingest_journal import (
                RelationTypeTracker,
                _process_journal,
            )

            index = entity_match.build_entity_index(client)
            # Known-entity names for new-entity dedup: the index is keyed by
            # entity IDs, so map back through the names (passing IDs here
            # would silently disable new-entity dedup).
            name_to_id = {data['name']: eid for eid, data in index.items()}
            known_names = set(name_to_id.keys())
            tracker = RelationTypeTracker()
            tracker.load()

            journal_data = None
            # No `since` filter: the sync cursor may already have advanced
            # past this journal, and a retry must still find it.
            for j in client.get_journals(
                journal_types=pkg_config.SESSION_JOURNAL_TYPES or None,
            ):
                if j.get('name') == journal_name:
                    journal_data = j
                    break

            if journal_data is None:
                raise RuntimeError(f'Journal not found: {journal_name}')

            # Delegate to the shared per-journal engine (same code path as
            # run_ingest). Retries deliberately do NOT mark the journal
            # processed, so a later re-sync can still pick it up.
            _process_journal(
                journal_data,
                index,
                known_names,
                callbacks,
                tracker,
                cancelled_event=cancel_event,
                label=journal_name,
            )

        # Attach the SSE buffer BEFORE starting the worker thread so no early
        # frames are lost, then start the orchestrator job.
        with _sync_lock:
            _sync_buffers[job_id] = deque(maxlen=500)
        # ValueError: cancelled between create and start — job stays 'cancelled'.
        with contextlib.suppress(ValueError):
            sync_orchestrator.start_job(job_id, _retry_body)
        return jsonify({'job_id': job_id, 'status': 'running'})

    @app.route('/api/sync/entity-results')
    def sync_entity_results():
        """Persisted per-entity sync outcomes (backs the Sync-tab skipped list)."""
        status = request.args.get('status') or None
        journal = request.args.get('journal') or None
        try:
            results = _state.get_entity_results(status=status, journal_name=journal)
        except Exception as exc:
            return jsonify({'error': str(exc)}), 500
        return jsonify({'results': results})

    @app.route('/api/sync/regenerate-entity', methods=['POST'])
    def regenerate_entity():
        """Regenerate a proposal for an entity the LLM skipped during sync.

        Body: ``{'journal': '<name>'}`` (or ``journal_id``) and ``{'entity':
        '<name>'}``.  Re-runs synopsis proposal generation with a gentle
        reviewer-override note so the LLM proposes even minor updates; queues
        the result for review.  Returns ``{'ok': True, 'status':
        'queued'|'skipped'}`` or ``{'ok': False, 'error': ...}``.
        """
        body = request.get_json(silent=True) or {}
        journal_name = (body.get('journal') or '').strip()
        journal_id = body.get('journal_id')
        entity_name = (body.get('entity') or '').strip()
        if not entity_name or (not journal_name and journal_id in (None, '')):
            return jsonify({'ok': False, 'error': 'Missing journal or entity name'}), 400

        import datetime as _dt

        run_id = _dt.datetime.now(_dt.timezone.utc).isoformat()

        # Import here to avoid circular imports at module level (same pattern
        # as the retry-journal endpoint above).
        from kanka_wiki_updater.sync.ingest_journal import (
            RelationTypeTracker,
            find_mentioned_entities,
        )
        from kanka_wiki_updater.sync.synopsis_generator import build_synopsis_proposal

        client = KankaClient()

        # --- Locate the source journal (no cursor filter: the journal may
        #     predate lastSync, e.g. after a completed sync run) ----------
        src_journal = None
        if journal_id not in (None, ''):
            try:
                src_journal = client.get_journal(int(journal_id))
            except Exception:
                src_journal = None
        if src_journal is None and journal_name:
            try:
                journals = client.get_journals(journal_types=pkg_config.SESSION_JOURNAL_TYPES or None)
            except Exception as exc:
                return jsonify({'ok': False, 'error': f'Cannot contact Kanka: {exc}'}), 502
            for j in journals:
                if j.get('name') == journal_name:
                    src_journal = j
                    break
        if not src_journal:
            return jsonify({'ok': False, 'error': 'Journal not found'}), 404
        jname = src_journal.get('name') or journal_name

        # --- Resolve the entity by name (mentioned-in-journal first) -----
        try:
            index = entity_match.build_entity_index(client)
        except Exception as exc:
            return jsonify({'ok': False, 'error': f'Cannot build entity index: {exc}'}), 502

        target = None
        try:
            mentioned = find_mentioned_entities(src_journal.get('entry', '') or '', index)
        except Exception:
            mentioned = []
        for eid in mentioned:
            ent = index.get(eid)
            if ent and (ent.get('name') or '').strip().lower() == entity_name.lower():
                target = (eid, ent)
                break
        if target is None:
            # Fallback: exact name match anywhere in the wiki (strict — no fuzzy).
            fallback_eid = entity_match.exact_entity_match(entity_name, index)
            if fallback_eid is not None:
                target = (fallback_eid, index[fallback_eid])
        if target is None:
            return jsonify({'ok': False, 'error': f'Entity "{entity_name}" not found'}), 404
        eid, ent = target

        # --- Regenerate with the gentle reviewer-override note -----------
        tracker = RelationTypeTracker()
        tracker.load()
        result = build_synopsis_proposal(eid, ent, src_journal, index, relation_tracker=tracker, force=True)

        if result is None:
            _state.record_entity_result(jname, entity_name, 'skipped', run_id=run_id)
            return jsonify({'ok': True, 'status': 'skipped', 'journal': jname, 'entity': entity_name})
        if not isinstance(result, dict) or 'proposal_type' not in result:
            err = (
                result.get('_llm_error', 'Unexpected LLM output')
                if isinstance(result, dict)
                else 'Unexpected LLM output'
            )
            _state.record_entity_result(jname, entity_name, 'error', error_message=err, run_id=run_id)
            return jsonify({'ok': False, 'status': 'error', 'error': err})

        _state.record_entity_result(jname, entity_name, 'done', run_id=run_id)
        _state.append_to_queue([result])
        return jsonify({'ok': True, 'status': 'queued', 'journal': jname, 'entity': entity_name})

    return app


def main():
    """Entry point for `python -m kanka_wiki_updater.review_web`."""
    app = create_app()
    print('Starting Kanka Wiki Review UI...')
    print('Open http://127.0.0.1:5555 in your browser')
    app.run(host='127.0.0.1', port=5555, debug=False)


if __name__ == '__main__':
    main()
