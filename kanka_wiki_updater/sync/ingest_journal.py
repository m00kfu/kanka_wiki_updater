#!/usr/bin/env python3
"""Ingest engine: pull session-note journals from Kanka, identify mentioned entities,
call the LLM to propose wiki updates, and queue proposals for human review.

This module is the shared core used by both the CLI and the web
backend (review.web). It accepts pluggable callback functions so any frontend
can receive structured progress events without parsing terminal output.

Usage — programmatic:
    from kanka_wiki_updater.sync.ingest_journal import run_ingest, build_entity_index, find_mentioned_entities
    from kanka_wiki_updater.sync.sync_events import IngestCallbacks, merge_callbacks

    # merge_callbacks validates keys against IngestCallbacks (typos raise ValueError)
    callbacks: IngestCallbacks = merge_callbacks({
        'entity_started': lambda e, j: ...,
        'llm_result':     lambda e, j, ok, data: ...,
        'proposal_queued': lambda p: ...,
        'new_entity_suggestion': lambda s, jn: ...,
        'journal_completed': lambda j, n_entities, n_suggestions: ...,
        # full key list and signatures: sync_events.IngestCallbacks
    })
    run_ingest(callbacks=callbacks)

Usage — CLI (logging handlers installed by main() reproduce the familiar terminal output):
    python -m kanka_wiki_updater.sync.ingest_journal [--limit N]
"""

import argparse
import logging
import re
import sys
import time

from kanka_wiki_updater.core import config, state
from kanka_wiki_updater.core.debug import make_debug
from kanka_wiki_updater.core.entity_match import build_entity_index
from kanka_wiki_updater.core.kanka_client import KankaClient
from kanka_wiki_updater.core.mentions import (
    MENTION_DISPLAY_RE,
    fuzzy_name_matches,
    linked_entity_ids,
    strip_html,
)
from kanka_wiki_updater.core.text_utils import looks_truncated
from kanka_wiki_updater.sync.relation_types import RelationTypeTracker
from kanka_wiki_updater.sync.sync_events import (
    PROPOSAL_STATUS_PENDING,
    PROPOSAL_TYPE_NEW_ENTITY,
    PROPOSAL_TYPE_UPDATE,
    default_callbacks,
    merge_callbacks,
)
from kanka_wiki_updater.sync.synopsis_generator import (
    NEW_ENTITY_SYSTEM_PROMPT,
    NEW_ENTITY_USER_PROMPT_TEMPLATE,
    _build_journal_url,
    _is_known_entity,
    build_synopsis_proposal,
    chat_json,
)

logger = logging.getLogger(__name__)

_debug = make_debug('INGEST')


# ---------------------------------------------------------------------------
# Callback contract — declared in sync_events; re-exported here for back-compat
# ---------------------------------------------------------------------------

# Back-compat alias: the contract home is sync_events.default_callbacks()
# (tests and any external callers may import either name).
_default_callbacks = default_callbacks


# ---------------------------------------------------------------------------
# Business logic
# ---------------------------------------------------------------------------


def find_mentioned_entities(journal_entry_raw, index):
    """Find entity IDs mentioned in a journal entry via wiki links and fuzzy name matching."""
    ids = linked_entity_ids(journal_entry_raw)
    names_by_id = {eid: data['name'] for eid, data in index.items()}
    ids |= fuzzy_name_matches(strip_html(journal_entry_raw), names_by_id)
    return [eid for eid in ids if eid in index]


DATE_RE = re.compile(r'(\d{1,5})-(\d{1,2})-(\d{1,2})')


def journal_sort_key(journal):
    """Chronological sort key based on the journal's in-fiction date."""
    raw = journal.get('date') or ''
    raw = raw.strip() if isinstance(raw, str) else str(raw).strip() if raw else ''
    match = DATE_RE.match(raw)
    if match:
        year, month, day = (int(g) for g in match.groups())
        return (0, year, month, day, journal.get('created_at', '') or '')

    year = journal.get('calendar_year')
    if year is not None:
        return (
            0,
            int(year),
            journal.get('calendar_month') or 0,
            journal.get('calendar_day') or 0,
            journal.get('created_at', '') or '',
        )

    return (1, 0, 0, 0, journal.get('created_at', '') or '')


def propose_new_entities(journal, known_names):
    """Ask the LLM once per journal whether it mentions any character or location not already a known entity.

    Existing wiki links like ``[character:123456|R]`` are masked to
    ``[character:123456]`` before scanning so the LLM does not mistake the
    display-name portion ("R") for a new character name.
    """
    session_text = strip_html(journal.get('entry', '') or '')
    if not session_text.strip():
        return []
    # Mask existing entity links so their display names aren't picked up
    # as new-entity suggestions (e.g. [character:123456|R] → [character:123456]).
    session_text = MENTION_DISPLAY_RE.sub(r'\1]', session_text)

    user_prompt = NEW_ENTITY_USER_PROMPT_TEMPLATE.format(
        known_names='\n'.join(f'- {n}' for n in sorted(known_names)) or '(none yet)',
        journal_name=journal.get('name') or 'Session note',
        journal_date=journal.get('date') or journal.get('created_at', '') or '',
        session_text=session_text,
    )
    try:
        result = chat_json(NEW_ENTITY_SYSTEM_PROMPT, user_prompt)
    except Exception as e:
        logger.warning('  ! LLM error scanning for new entities: %s', e)
        return []

    known_lower = {n.lower() for n in known_names}
    proposals = []
    for candidate in result.get('new_entities', []) or []:
        name = (candidate.get('name') or '').strip()
        if not name or name.lower() in known_lower:
            continue

        if _is_known_entity(name, known_names):
            logger.warning('      ! Skipping "%s" -- matches existing entity (substring/fuzzy)', name)
            continue

        suggested_type = (candidate.get('suggested_type') or 'character').strip().lower()
        if suggested_type not in ('character', 'location'):
            suggested_type = 'character'

        draft = (candidate.get('draft_entry') or '').strip()
        # Skip proposals where the LLM returned no actual content.
        if not draft:
            logger.warning('      ! Skipping "%s" — LLM returned empty draft_entry', name)
            continue

        is_truncated = looks_truncated(draft)

        journal_id = getattr(journal, 'id', None) or (journal.get('id') if isinstance(journal, dict) else None)
        proposals.append(
            {
                'proposal_type': PROPOSAL_TYPE_NEW_ENTITY,
                'entity_name': name,
                'suggested_type': suggested_type,
                'draft_entry': candidate.get('draft_entry', ''),
                'reason': candidate.get('reason', ''),
                'source_journal': journal.get('name'),
                '_journal_id': journal_id,
                '_source_journal_url': _build_journal_url(journal_id) if journal_id else None,
                'truncated': is_truncated,
                'status': PROPOSAL_STATUS_PENDING,
            }
        )
        known_lower.add(name.lower())
    return proposals


# ---------------------------------------------------------------------------
# Core ingest engine with callback support
# ---------------------------------------------------------------------------


def _process_journal(journal, index, known_names, cbs, tracker, cancelled_event=None, label=None):
    """Process a single journal end-to-end and queue its proposals.

    Shared core for both :func:`run_ingest` and the web retry-journal path:
    entity discovery, new-entity scanning, per-entity synopsis proposals
    (with an LLM-error fallback proposal), callback emission, and mid-journal
    cancellation with partial-proposal rollback.

    Parameters
    ----------
    journal : dict
        Journal as returned by ``KankaClient.get_journals``.
    index : dict
        Entity index keyed by entity ID (see :func:`build_entity_index`).
    known_names : set[str]
        Mutable set of known entity names; new-entity suggestions are added
        to it so later journals don't re-propose them.
    cbs : dict[str, callable]
        Merged callback map (see :func:`sync_events.merge_callbacks`).
    tracker : RelationTypeTracker
        Loaded relation-type tracker passed through to ``build_synopsis_proposal``.
    cancelled_event : threading.Event | None
        Checked after each entity's LLM call completes; when set, processing
        stops for this journal and its partial proposals are rolled back.
    label : str | None
        Fallback journal name for the ``journal_completed`` callback when the
        journal dict has no ``name`` key.

    Returns
    -------
    dict
        ``{'updates_queued': int, 'new_entities': int, 'has_units': bool,
        'cancelled': bool}`` — counts for the caller to accumulate.
    """
    cancelled_during_journal = False

    mentioned = find_mentioned_entities(journal.get('entry', ''), index)
    new_candidates = propose_new_entities(journal, known_names)
    has_units = bool(mentioned) or bool(new_candidates)

    journal_entity_count = 0

    # --- Discover entities for this journal (fast, no LLM) ---------------
    # New-entity names first so they appear before existing updates
    # both in the sync progress display and in the proposal queue.
    entity_names_for_journal = []
    for candidate in new_candidates:
        entity_names_for_journal.append(candidate['entity_name'])
    for eid in mentioned:
        if eid in index:
            entity_names_for_journal.append(index[eid]['name'])

    if has_units:
        logger.info('      %s', journal.get('name'))

        # Emit full list of entities upfront so the UI can display them all.
        cbs['journal_entities_discovered'](
            journal.get('name', ''),
            entity_names_for_journal,
        )

        # Track per-entity success/failure for individual status emission
        entity_ok = {}

        # New-entity scanning (first, so they appear before updates in the queue)
        if new_candidates:
            logger.info(
                '      + %d new entity suggestion(s): %s',
                len(new_candidates),
                ', '.join(f'{c["entity_name"]} ({c["suggested_type"]})' for c in new_candidates),
            )
            journal_name = journal.get('name', '')
            for candidate in new_candidates:
                state.append_to_queue([candidate])
                known_names.add(candidate['entity_name'])
                cbs['new_entity_suggestion'](candidate, journal_name)

        for eid in mentioned:
            try:
                entity = index[eid]
            except KeyError:
                logger.warning('      ! Entity %s not found in index — skipping', eid)
                continue

            cbs['entity_started'](entity['name'], journal.get('name', ''))

            try:
                proposal = build_synopsis_proposal(eid, entity, journal, index, relation_tracker=tracker)
            except Exception as e:
                logger.warning('      ! Error processing %s: %s', entity['name'], e)
                proposal = {'_llm_error': str(e)}

            llm_result_data = None  # payload for llm_result callback

            if isinstance(proposal, dict) and 'proposal_type' in proposal:
                state.append_to_queue([proposal])
                journal_entity_count += 1
                entity_ok[eid] = True
                cbs['proposal_queued'](proposal)
            elif isinstance(proposal, dict) and '_llm_error' in proposal:
                # LLM call failed — still queue a minimal proposal so the user
                # can retry it (regenerate) from the review UI instead of needing
                # to re-run the entire sync pipeline.
                error_proposal = {
                    'proposal_type': PROPOSAL_TYPE_UPDATE,
                    'entity_id': eid,
                    'entity_kind': entity['kind'],
                    'entity_local_id': entity['local_id'],
                    'entity_name': entity['name'],
                    'source_journal': journal.get('name'),
                    '_journal_id': journal['id'],
                    '_source_journal_url': _build_journal_url(journal['id']),
                    'previous_entry': entity['entry'] or '',
                    'previous_entry_full': entity['entry'] or '',
                    'proposed_entry': '',
                    'change_summary': '',
                    'relation_changes': [],
                    'uncertain': [],
                    'truncated': False,
                    '_llm_error': proposal['_llm_error'],
                    'status': PROPOSAL_STATUS_PENDING,
                }
                state.append_to_queue([error_proposal])
                journal_entity_count += 1
                entity_ok[eid] = False
                llm_result_data = proposal  # carries _llm_error key
                cbs['proposal_queued'](error_proposal)
            else:
                # No meaningful change — LLM decided skip (not an error).
                # Pass _no_proposal flag so downstream can mark as 'skipped'.
                entity_ok[eid] = True
                llm_result_data = {'_no_proposal': True}

            # Emit completion status IMMEDIATELY after this entity's LLM call
            # completes, so the UI updates in real-time instead of waiting for
            # ALL entities to finish before showing any results.
            ok = entity_ok.get(eid, False)
            cbs['llm_result'](entity['name'], journal.get('name', ''), ok, llm_result_data)

            # Check for cancellation after each entity's LLM call completes.
            # The in-flight LLM call cannot be interrupted, but subsequent
            # entities won't start processing once cancelled.
            if cancelled_event is not None and cancelled_event.is_set():
                logger.info(
                    "\nSync cancelled by user after processing %d entity(ies) for '%s'.",
                    journal_entity_count,
                    journal.get('name', ''),
                )
                cancelled_during_journal = True
                # Roll back this journal's partial proposals: the journal stays
                # unprocessed, so the next run regenerates it — leaving the
                # already-queued entries would duplicate them on the re-run.
                removed = state.delete_pending_journal_proposals(journal['id'], journal_title=journal.get('name'))
                if removed:
                    logger.info('      Removed %d partial proposal(s) for this journal.', removed)
                break

        # New-entity candidates always succeed (no LLM synopsis step).
        if new_candidates and not cancelled_during_journal:
            for candidate in new_candidates:
                cbs['llm_result'](candidate['entity_name'], journal.get('name', ''), True, candidate)

    # Mark journal as completed. The callback fires even when cancelled —
    # callers decide what to do with a partially-processed journal.
    cbs['journal_completed'](journal.get('name', label or ''), journal_entity_count, len(new_candidates))

    return {
        'updates_queued': journal_entity_count,
        'new_entities': len(new_candidates),
        'has_units': has_units,
        'cancelled': cancelled_during_journal,
    }


def run_ingest(client=None, callbacks=None, limit=None, cancelled_event=None):
    """Run the journal ingestion pipeline.

    This is the shared core used by both CLI and web backends. It fetches new
    session-note journals from Kanka, identifies mentioned entities, calls the LLM
    per entity to generate wiki update proposals, and queues those proposals for
    human review.

    Parameters
    ----------
    client : KankaClient | None
        Pre-built API client. If None, a fresh one is created (CLI default).
    callbacks : Mapping[str, callable] | None
        Callback overrides keyed by event name. Validated against
        ``sync_events.IngestCallbacks`` by ``sync_events.merge_callbacks`` —
        unknown keys or non-callable values raise ``ValueError``. Missing keys
        fall back to no-ops.
    limit : int | None
        Max number of new journals to process this run (oldest-first).
    cancelled_event : threading.Event | None
        If provided, the pipeline checks ``cancelled_event.is_set()`` before
        processing each journal and stops when it becomes set.  The web UI
        passes its module-level cancellation event so users can abort a sync
        from the browser.

    Returns
    -------
    dict
        Summary: {'total_proposals': int, 'total_new_entities': int,
                  'journals_processed': int, 'entities_processed': int}
    """
    if client is None:
        client = KankaClient()

    cbs = merge_callbacks(callbacks)

    # --- Phase 1: Build entity index ----------------------------------------
    logger.info('Building character/location index...')
    index = build_entity_index(client)
    name_to_id = {data['name']: eid for eid, data in index.items()}

    last_sync = state.get_last_sync()
    logger.info('Fetching journals since: %s', last_sync or '(beginning -- full history)')
    journals = client.get_journals(since=last_sync, journal_types=config.SESSION_JOURNAL_TYPES or None)
    logger.info('Fetched %d journal(s) from Kanka.', len(journals))

    processed_ids = state.get_processed_journal_ids()
    to_process = [j for j in journals if j['id'] not in processed_ids]
    to_process.sort(key=journal_sort_key)

    total_new = len(to_process)
    if limit is not None and limit < total_new:
        to_process = to_process[:limit]
        logger.info(
            '%d journal(s) are new; processing the oldest %d this run (%d will remain queued for a future run).',
            total_new,
            len(to_process),
            total_new - len(to_process),
        )
    else:
        logger.info('%d journal(s) are new; processing oldest-first.', total_new)

    # --- Phase 2: Process journals -------------------------------------------
    known_names = set(name_to_id.keys())

    # Build a relation type tracker so the LLM knows about existing types.
    relation_tracker = RelationTypeTracker()
    relation_tracker.load()
    total_proposals = 0
    total_new_entities = 0
    total_journals_processed = 0
    total_entities_processed = 0

    cbs['sync_started'](len(to_process), None)

    for i, journal in enumerate(to_process, start=1):
        # Check for cancellation request before processing each journal.
        if cancelled_event is not None and cancelled_event.is_set():
            logger.info('\nSync cancelled by user after processing %d journal(s).', total_journals_processed)
            break

        t0 = time.time()
        result = _process_journal(
            journal,
            index,
            known_names,
            cbs,
            relation_tracker,
            cancelled_event=cancelled_event,
            label=f'Journal {i}',
        )
        total_proposals += result['updates_queued']
        total_new_entities += result['new_entities']
        if result['has_units']:
            total_entities_processed += result['updates_queued'] + result['new_entities']

        # Mark journal as completed.
        total_journals_processed += 1
        if not result['cancelled']:
            state.mark_journal_processed(journal['id'], title=journal.get('name'))
            elapsed = time.time() - t0
            mins, secs = divmod(int(elapsed), 60)
            logger.info(
                "      (%d/%d) '%s' processed in %02d:%02d", i, len(to_process), journal.get('name'), mins, secs
            )

    # --- Phase 3: Finalize --------------------------------------------------
    if journals and len(to_process) == total_new:
        newest = max(j['updated_at'] for j in journals)
        state.set_last_sync(newest)

    cbs['sync_completed'](total_proposals, total_new_entities)

    summary = {
        'total_proposals': total_proposals,
        'total_new_entities': total_new_entities,
        'journals_processed': total_journals_processed,
        'entities_processed': total_entities_processed,
    }

    if total_proposals or total_new_entities:
        logger.info(
            '\nQueued %d synopsis update(s) and %d new entity suggestion(s) this run.',
            total_proposals,
            total_new_entities,
        )
        logger.info('Run `python -m kanka_wiki_updater.review` to review and publish them.')
    else:
        logger.info('\nNothing to queue this run.')

    return summary


def run_single_journal(client, journal_name, callbacks=None, cancelled_event=None):
    """Re-run one named journal through the ingestion pipeline.

    Retry path behind the web UI's ``/api/sync/retry-journal``: unlike
    :func:`run_ingest` it ignores the sync cursor and the processed-journal
    filter (the cursor may already have advanced past this journal), and —
    like the retry route it replaces — deliberately does NOT mark the journal
    processed, so a later regular sync can still pick it up.

    Parameters
    ----------
    client : KankaClient
        Pre-built API client (the web layer owns client lifecycle).
    journal_name : str
        Exact in-fiction title of the journal to re-process.
    callbacks : Mapping[str, callable] | None
        Callback overrides, validated by ``sync_events.merge_callbacks``
        (same contract as :func:`run_ingest`).
    cancelled_event : threading.Event | None
        Cooperative cancellation event passed to :func:`_process_journal`.

    Raises
    ------
    RuntimeError
        If no journal with *journal_name* exists in the campaign.

    Returns
    -------
    dict
        Summary from :func:`_process_journal` (`updates_queued`,
        ``new_entities``, ``has_units``, ``cancelled``).
    """
    cbs = merge_callbacks(callbacks)

    logger.info('Building character/location index...')
    index = build_entity_index(client)
    # Known-entity names for new-entity dedup: the index is keyed by entity
    # IDs, so map back through the names (passing IDs here would silently
    # disable new-entity dedup).
    known_names = {data['name'] for data in index.values()}

    tracker = RelationTypeTracker()
    tracker.load()

    journal_data = None
    # No `since` filter: the sync cursor may already have advanced past this
    # journal, and a retry must still find it.
    for j in client.get_journals(journal_types=config.SESSION_JOURNAL_TYPES or None):
        if j.get('name') == journal_name:
            journal_data = j
            break

    if journal_data is None:
        raise RuntimeError(f'Journal not found: {journal_name}')

    logger.info("Re-processing journal '%s'", journal_name)
    return _process_journal(
        journal_data,
        index,
        known_names,
        cbs,
        tracker,
        cancelled_event=cancelled_event,
        label=journal_name,
    )


# ---------------------------------------------------------------------------
# CLI entry point (owns presentation: logging handlers + run_ingest)
# ---------------------------------------------------------------------------


def _configure_cli_logging():
    """Attach CLI handlers to the module logger (called only from main()).

    Reproduces the pre-M13 terminal output: INFO progress on stdout, WARNING+
    diagnostics on stderr, bare-message format. Idempotent — repeated calls do
    not stack handlers. Web/test code paths never call this, so the shared core
    stays silent there (records propagate to the root logger, where unhandled
    WARNING+ goes to stderr via ``logging.lastResort``).
    """
    if logger.handlers:
        return

    logger.setLevel(logging.INFO)
    logger.propagate = False

    class _BelowWarning(logging.Filter):
        def filter(self, record):
            return record.levelno < logging.WARNING

    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.setLevel(logging.INFO)
    stdout_handler.addFilter(_BelowWarning())
    stdout_handler.setFormatter(logging.Formatter('%(message)s'))

    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setLevel(logging.WARNING)
    stderr_handler.setFormatter(logging.Formatter('%(message)s'))

    logger.addHandler(stdout_handler)
    logger.addHandler(stderr_handler)


def main(limit=None):
    """CLI entry point for `python -m kanka_wiki_updater.sync.ingest_journal [--limit N]`."""
    _configure_cli_logging()
    run_ingest(limit=limit)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Ingest new Kanka session journals into proposed wiki updates.')
    parser.add_argument(
        '--limit',
        type=int,
        default=config.JOURNAL_BATCH_LIMIT,
        help='Max number of new journals to process this run, oldest-first. '
        'Defaults to JOURNAL_BATCH_LIMIT in .env, or unlimited if unset.',
    )
    args = parser.parse_args()
    main(limit=args.limit)
