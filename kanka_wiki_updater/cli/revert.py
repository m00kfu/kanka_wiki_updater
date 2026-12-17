#!/usr/bin/env python3
"""
Revert the most recent `review` run's applied changes.

Undoes things in the reverse order they were applied: relation changes and
synopsis edits from "update" proposals first, then "new_entity" creations
last (so a relation pointing at a newly-created entity gets removed before
the entity itself does).

Two scopes:
  - default: undo the single most recent *unreverted* batch.
  - ``--journal <id-or-title>``: undo *every* unreverted change originating
    from one journal (newest batch first), delete that journal's queue
    proposals, and un-mark the journal as processed so the next sync run
    regenerates genuinely new proposals for it.

Limitations:
  - A batch applied before this revert tool existed isn't recorded with
    enough detail (prior relation state, created entity IDs) to undo
    automatically.

Usage:
    python -m kanka_wiki_updater.cli.revert
    python -m kanka_wiki_updater.cli.revert --journal 187848
    python -m kanka_wiki_updater.cli revert --journal "2026-07-25 - Too Many Cooks"
"""

import argparse
import contextlib
import io
import re

from kanka_wiki_updater.core import colors, state
from kanka_wiki_updater.core.entity_match import rel_id, rel_target
from kanka_wiki_updater.core.kanka_client import KankaClient, KankaError, endpoint_for_kind
from kanka_wiki_updater.sync.sync_events import PROPOSAL_TYPE_NEW_ENTITY

_ANSI_RE = re.compile(r'\x1b\[[0-9;]*m')


def _strip_ansi(text):
    return _ANSI_RE.sub('', text)


def _entry_journal(entry):
    """(journal_id, title) pair for a batch entry or queue proposal.

    Current entries carry ``_journal_id`` (an int) plus ``source_journal``
    (the title); older entries may only have the title. Either may be None.
    """
    jid = entry.get('_journal_id')
    return (str(jid) if jid is not None else None, entry.get('source_journal') or None)


def collect_journal_batches(journal_key=None):
    """Group all unreverted applied-batch entries by source journal.

    Journal identity is ``_journal_id`` when present, falling back to the
    ``source_journal`` title for older entries that lack it. Returns
    ``{group_key: group}`` ordered newest-first by last activity; each group:

        {'journal_key', 'journal_id', 'title', 'batches': [run_id, ...],
         'batch_entries': [(run_id, entries), ... newest first],
         'entries': [... in application order ...], 'change_count',
         'first_applied', 'last_applied'}

    *journal_key* (a journal id or title) narrows the result to the matching
    group(s); an unknown key returns {}.
    """
    groups = {}
    for batch in state.get_applied_batches():  # newest first
        touched = {}  # group key -> entries of THIS batch for that group
        for entry in batch['entries']:
            jid, title = _entry_journal(entry)
            key = jid or title
            if key is None:
                # Unattributable to a journal -- only the last-batch CLI mode
                # can undo these; they stay out of the journal grouping.
                continue
            g = groups.get(key)
            if g is None:
                g = groups[key] = {
                    'journal_key': key,
                    'journal_id': jid,
                    'title': title,
                    'batches': [],
                    'batch_entries': [],  # [(run_id, entries)] newest first
                    'change_count': 0,
                    'first_applied': None,
                    'last_applied': None,
                }
            touched.setdefault(key, []).append(entry)
            g['change_count'] += 1
            ts = batch.get('created_at')
            if ts:
                if g['first_applied'] is None or ts < g['first_applied']:
                    g['first_applied'] = ts
                if g['last_applied'] is None or ts > g['last_applied']:
                    g['last_applied'] = ts
        for key, batch_ents in touched.items():
            g = groups[key]
            if batch['run_id'] not in g['batches']:
                g['batches'].append(batch['run_id'])
            # Only this group's share of the batch -- a batch may in theory
            # span journals; reverting one journal must not touch the other's.
            g['batch_entries'].append((batch['run_id'], list(batch_ents)))
    for g in groups.values():
        # Flatten oldest batch first, stored order kept within each batch:
        # application order. Reverting iterates reversed(g['entries']),
        # which yields newest-batch-first with entries reversed within each
        # batch -- the same order the CLI last-batch revert uses.
        flat = []
        for _run_id, ents in reversed(g['batch_entries']):
            flat.extend(ents)
        g['entries'] = flat
    if journal_key is not None:
        key = str(journal_key)
        groups = {k: g for k, g in groups.items() if k == key or g['journal_id'] == key or g['title'] == key}
    return dict(sorted(groups.items(), key=lambda kv: kv[1]['last_applied'] or '', reverse=True))


def _warn(msg, warnings):
    """Print a yellow ``!`` warning line and record it structurally.

    *warnings* is the collect-mode sink (``list | None``): when provided, the
    plain message is appended so web callers get structured warnings instead
    of scraping the ``'!'`` prefix out of captured output.  CLI mode passes
    ``None`` and only sees the printed line, as before.
    """
    print(colors.yellow(f'  ! {msg}'))
    if warnings is not None:
        warnings.append(msg)


def _revert_entry(entry, client, warnings=None, rels_memo=None):
    """Revert one batch entry (new-entity creation or update); prints progress."""
    print('\n' + colors.dim('-' * 70))
    if entry.get('proposal_type') == PROPOSAL_TYPE_NEW_ENTITY:
        revert_new_entity_entry(entry, client, warnings=warnings)
    else:
        revert_update_entry(entry, client, warnings=warnings, rels_memo=rels_memo)


def revert_journal(journal_key, client, collect=False, on_progress=None):
    """Revert every unreverted change originating from *journal_key* and
    make the journal fully re-syncable.

    Batches are undone newest-first, entries in reverse application order
    within each batch (same order as the classic last-batch revert). Each
    reverted batch is marked as reverted in the DB. Afterwards the journal's
    queue proposals are deleted and it is un-marked as processed, so the next
    sync run regenerates genuinely new proposals for it. The un-mark happens
    even when individual reverts failed -- re-syncing is the recovery path.

    Returns ``{'journal_key', 'title', 'reverted_batches': [...],
    'results': [{'entity_name', 'proposal_type', 'kind', 'ok', 'messages',
    'warnings'}], 'failed': int, 'proposals_removed': int,
    'journal_unmarked': bool}``.  With *collect*, per-entry output is
    captured into *results* instead of printed, and soft warnings are also
    recorded structurally in each item's ``warnings`` list (used by the web
    route, which must not scrape ``'!'`` prefixes out of *messages*).

    *on_progress* (optional) is called as ``on_progress(phase, payload)``
    once per entry so long-running callers (the web revert job) can stream
    live status: ``'entry_start'`` before an entry is reverted and
    ``'entry_done'`` after, each with ``{'index', 'total', 'entity_name',
    'kind', 'proposal_type'}`` (``entry_done`` adds ``ok`` and ``warnings``).
    The CLI passes nothing and is unaffected.
    """
    groups = collect_journal_batches(journal_key)
    result = {
        'journal_key': journal_key,
        'title': None,
        'reverted_batches': [],
        'results': [],
        'failed': 0,
        'proposals_removed': 0,
        'journal_unmarked': False,
    }
    if not groups:
        return result
    result['title'] = next((g['title'] for g in groups.values() if g['title']), None)

    # Per-owner get_relations memo shared across this whole revert run: the
    # same owner can appear in several entries (reciprocal changes land on
    # the target), and each mutation pops the entry so state stays fresh.
    rels_memo = {}

    total_entries = sum(len(g['entries']) for g in groups.values())
    processed = 0  # entries fully reverted so far (drives on_progress index)

    for group in groups.values():  # newest group first (collect sorts)
        for entry in reversed(group['entries']):
            item = {
                'entity_name': entry.get('entity_name'),
                'proposal_type': entry.get('proposal_type'),
                'kind': (entry.get('entity_kind') or entry.get('created_kind') or entry.get('suggested_type')),
                'ok': True,
                'messages': [],
                'warnings': [],
            }
            if on_progress is not None:
                on_progress(
                    'entry_start',
                    {
                        'index': processed + 1,
                        'total': total_entries,
                        'entity_name': item['entity_name'],
                        'proposal_type': item['proposal_type'],
                        'kind': item['kind'],
                    },
                )
            buf = io.StringIO()
            try:
                if collect:
                    with contextlib.redirect_stdout(buf):
                        _revert_entry(entry, client, warnings=item['warnings'], rels_memo=rels_memo)
                else:
                    _revert_entry(entry, client, rels_memo=rels_memo)
            except Exception as e:
                item['ok'] = False
                result['failed'] += 1
                msg = f'Failed to revert this entry: {e}'
                err = f'! {msg}'
                if collect:
                    partial = [line.strip() for line in _strip_ansi(buf.getvalue()).splitlines() if line.strip()]
                    item['messages'] = [*partial, err]
                    item['warnings'].append(msg)
                else:
                    print(colors.red(f'  {err}'))
            else:
                if collect:
                    item['messages'] = [
                        line.strip() for line in _strip_ansi(buf.getvalue()).splitlines() if line.strip()
                    ]
            result['results'].append(item)
            processed += 1
            if on_progress is not None:
                on_progress(
                    'entry_done',
                    {
                        'index': processed,
                        'total': total_entries,
                        'entity_name': item['entity_name'],
                        'proposal_type': item['proposal_type'],
                        'kind': item['kind'],
                        'ok': item['ok'],
                        'warnings': list(item['warnings']),
                    },
                )
        for run_id in group['batches']:
            state.mark_batch_reverted(run_id)
            result['reverted_batches'].append(run_id)

    # Make the journal re-syncable: drop its stale proposals so nothing
    # outdated lingers, and un-mark it as processed so the next sync
    # regenerates fresh ones.
    result['proposals_removed'] = purge_journal_proposals(journal_key)
    any_group = next(iter(groups.values()))
    jid = any_group['journal_id']
    unmarked = state.unmark_journal_processed(
        journal_id=int(jid) if jid else None,
        title=any_group['title'],
    )
    result['journal_unmarked'] = bool(unmarked)
    return result


def purge_journal_proposals(journal_key):
    """Delete every queue proposal originating from *journal_key* -- applied,
    pending, and rejected alike -- so the journal can be re-synced cleanly
    without stale duplicates. Returns the number of proposals removed.
    """
    key = str(journal_key)

    def _modifier(data):
        proposals = data.get('proposals', [])
        kept = []
        removed = 0
        for proposal in proposals:
            jid, title = _entry_journal(proposal)
            if jid == key or title == key:
                removed += 1
            else:
                kept.append(proposal)
        data['proposals'] = kept
        _modifier.removed = removed

    state.update_queue(_modifier)
    return getattr(_modifier, 'removed', 0)


def revert_relation_result(entity_id, rr, client, warnings=None, rels_memo=None):
    """Best-effort undo of one relation change. Always (re-)fetches current
    relations and matches by target_id rather than trusting a cached
    relation id, since that id may not have been available at apply time.

    *rels_memo* is a per-owner ``get_relations`` cache shared across one
    revert run (same pattern as sync_engine's ``rels_memo``): R relation
    results on the same owner share one fetch. Any successful mutation pops
    the owner's entry so later results re-fetch fresh state. ``None`` (the
    default) creates a local dict, so direct callers keep working.
    """
    if rels_memo is None:
        rels_memo = {}
    # The relation may be owned by a different entity than the proposal's:
    # reciprocal / two-way changes are applied against the *target*, so undo
    # them against whoever actually owns them. Batches recorded before the
    # revert tooling tracked owner_id fall back to the proposal's entity_id.
    owner_id = rr.get('owner_id') or entity_id
    if owner_id not in rels_memo:
        rels_memo[owner_id] = client.get_relations(owner_id)
    current = rels_memo[owner_id]
    existing = next((r for r in current if rel_target(r) == rr['target_id']), None)
    action_taken = rr['action_taken']

    if action_taken == 'created':
        if existing and rel_id(existing):
            client.delete_relation(owner_id, rel_id(existing))
            rels_memo.pop(owner_id, None)  # list changed
            print(colors.green(f'  - Removed relation -> {rr["target_name"]} (undoing a create)'))
        else:
            _warn(
                f"Couldn't find the relation -> {rr['target_name']} to remove -- it "
                f"may already be gone, or the API isn't returning an id for it.",
                warnings,
            )
    elif action_taken == 'updated':
        prev = rr.get('previous_relation') or {}
        if existing and rel_id(existing):
            client.update_relation(
                owner_id, rel_id(existing), relation=prev.get('relation'), attitude=prev.get('attitude')
            )
            rels_memo.pop(owner_id, None)  # list changed
            print(colors.green(f'  - Restored relation -> {rr["target_name"]} to its previous label/attitude'))
        else:
            _warn(f"Couldn't find the relation -> {rr['target_name']} to restore.", warnings)
    elif action_taken == 'deleted':
        prev = rr.get('previous_relation') or {}
        if existing:
            print(colors.dim(f'  (Relation -> {rr["target_name"]} already exists -- not re-creating it.)'))
        else:
            client.create_relation(owner_id, rr['target_id'], prev.get('relation', 'Related to'), prev.get('attitude'))
            rels_memo.pop(owner_id, None)  # list changed
            print(colors.green(f'  - Re-created relation -> {rr["target_name"]} (undoing a delete)'))


def revert_update_entry(entry, client, warnings=None, rels_memo=None):
    print(
        colors.bold(colors.cyan(f'{entry["entity_name"]} ({entry["entity_kind"]})'))
        + colors.dim(f'  <-  {entry["source_journal"]}')
    )

    # Reverse of application order: relations were applied after the
    # synopsis, so undo them first.
    for rr in reversed(entry.get('relation_results', [])):
        revert_relation_result(entry['entity_id'], rr, client, warnings=warnings, rels_memo=rels_memo)

    try:
        api_kind = endpoint_for_kind(entry['entity_kind'])
    except KankaError:
        _warn(f"Skipping synopsis restore: unknown entity kind '{entry['entity_kind']}'", warnings)
        return
    # ``previous_entry`` has journal citation tags stripped (it feeds the UI
    # diff and info-loss detection), so writing it back would wipe citations.
    # Prefer the verbatim pre-sync text when it was recorded.
    restore_text = entry.get('previous_entry_full') or entry['previous_entry']
    client.update_entity_entry(api_kind, entry['entity_local_id'], restore_text)
    print(colors.green('  - Synopsis restored to its pre-review version.'))


def revert_new_entity_entry(entry, client, warnings=None):
    kind = entry.get('created_kind')
    local_id = entry.get('created_local_id')
    print(colors.bold(colors.magenta(f'NEW {(kind or "?").upper()}: {entry["entity_name"]}')))

    if not local_id or not kind:
        _warn(
            "No record of this entity's Kanka ID -- can't delete it automatically. "
            "Remove it manually in Kanka if you don't want to keep it.",
            warnings,
        )
        return

    try:
        client.delete_entity(kind, local_id)
    except KankaError:
        _warn(
            f'Unknown entity kind "{kind}" -- can\'t delete it automatically. '
            "Remove it manually in Kanka if you don't want to keep it.",
            warnings,
        )
        return

    print(colors.green(f'  - Deleted the {kind} created during the last review.'))


def main(journal=None):
    """Interactive CLI revert.

    *journal* None: revert the most recent unreverted batch (classic
    behavior). Otherwise revert every unreverted change from that journal
    (by journal id or title) and reset its applied proposals to pending.
    """
    if journal is not None:
        _main_journal(journal)
        return
    batch = state.get_last_applied_batch()
    if not batch:
        print(
            "Nothing to revert. Either nothing's been applied yet, the most recent "
            "run was already reverted, or it predates this revert tool and wasn't "
            'recorded in enough detail to undo automatically.'
        )
        return

    entries = batch['entries']
    new_entity_entries = [e for e in entries if e.get('proposal_type') == PROPOSAL_TYPE_NEW_ENTITY]
    update_entries = [e for e in entries if e.get('proposal_type') != PROPOSAL_TYPE_NEW_ENTITY]

    print(colors.bold(f'Last review run ({batch["run_id"]}) applied {len(entries)} change(s):'))
    for e in update_entries:
        rel_note = f', {len(e["relation_results"])} relation change(s)' if e.get('relation_results') else ''
        print(f'  - update: {e["entity_name"]} ({e["entity_kind"]}){rel_note}')
    for e in new_entity_entries:
        print(f'  - new {e.get("created_kind") or e.get("suggested_type")}: {e["entity_name"]}')

    confirm = input(colors.cyan('\nRevert all of this? [y/n] ')).strip().lower()
    if confirm != 'y':
        print('Cancelled -- nothing was reverted.')
        return

    client = KankaClient()
    # Per-owner get_relations memo shared across this revert run (see
    # revert_relation_result); the loop below reverts every update entry.
    rels_memo = {}
    # Reverse the original application order overall too: updates (and their
    # relation changes) get undone before the new entities they might
    # reference, since new entities were always applied first.
    for entry in reversed(entries):
        print('\n' + colors.dim('-' * 70))
        try:
            if entry.get('proposal_type') == PROPOSAL_TYPE_NEW_ENTITY:
                revert_new_entity_entry(entry, client)
            else:
                revert_update_entry(entry, client, rels_memo=rels_memo)
        except Exception as e:
            print(colors.red(f'  ! Failed to revert this entry: {e}'))

    state.mark_batch_reverted(batch['run_id'])
    print(colors.bold('\nDone reverting the most recent review run.'))
    print(
        colors.dim(
            'Note: the underlying journal(s) are still marked as processed, so '
            "re-running the sync won't regenerate these proposals on its own."
        )
    )


def _main_journal(journal_key):
    groups = collect_journal_batches(journal_key)
    if not groups:
        print(
            f'Nothing to revert for journal "{journal_key}". Either no changes from '
            'it were ever applied, they were already reverted, or the batches predate '
            'the revert tool and were not recorded in enough detail to undo automatically.'
        )
        return
    group = next(iter(groups.values()))
    title = group['title'] or group['journal_key']
    print(
        colors.bold(
            f'Journal "{title}" has {group["change_count"]} unreverted change(s) '
            f'across {len(group["batches"])} batch(es):'
        )
    )
    for entry in reversed(group['entries']):
        if entry.get('proposal_type') == PROPOSAL_TYPE_NEW_ENTITY:
            print(
                f'  - new {entry.get("created_kind") or entry.get("suggested_type") or "?"}: {entry.get("entity_name")}'
            )
        else:
            rel_note = f', {len(entry["relation_results"])} relation change(s)' if entry.get('relation_results') else ''
            print(f'  - update: {entry.get("entity_name")} ({entry.get("entity_kind")}){rel_note}')

    confirm = input(colors.cyan('\nRevert all of this? [y/n] ')).strip().lower()
    if confirm != 'y':
        print('Cancelled -- nothing was reverted.')
        return

    client = KankaClient()
    result = revert_journal(journal_key, client)

    print(colors.bold(f'\nDone reverting {len(result["results"])} change(s) from "{title}".'))
    if result['failed']:
        print(colors.yellow(f'{result["failed"]} entr(ies) could not be fully reverted -- see above.'))
    if result['proposals_removed']:
        print(colors.dim(f'{result["proposals_removed"]} proposal(s) from this journal were removed.'))
    if result['journal_unmarked']:
        print(
            colors.dim(
                'This journal is no longer marked as processed -- run Sync to regenerate fresh proposals for it.'
            )
        )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(
        description='Revert applied Kanka wiki changes.',
    )
    parser.add_argument(
        '--journal',
        metavar='ID-OR-TITLE',
        help='revert every unreverted change from this journal '
        '(by journal id or title) instead of just the most recent batch',
    )
    main(journal=parser.parse_args().journal)
