"""Journal-revert conflict detection (first-touch recency).

Pure computation over the applied-batch groups returned by
``cli.revert.collect_journal_batches``; the web layer only serializes the
result.  Conflict rule: journal K conflicts on entity X only if some other
journal touched X in a batch newer than K's OLDEST batch touching X — so
reverting a journal never rolls entities back over changes applied by
NEWER unreverted batches, and the most recently applied journal never
warns.  run_id is an ISO-8601 UTC timestamp, so string compare is
chronological.
"""

from kanka_wiki_updater.cli import revert as revert_core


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


def compute_journal_conflicts(groups):
    """Return ``{journal_key: [conflict dicts]}`` for the batch groups.

    Each conflict dict: ``{'kind', 'local_id', 'name'}`` — an entity this
    journal touched that a NEWER journal also touched (reverting this
    journal would roll that entity back over the newer changes).
    """
    touched = {}
    for key, g in groups.items():
        per_group = {}
        for e in g['entries']:
            ident = _revert_identity(e)
            per_group[ident] = e.get('entity_name') or ident[1]
        touched[key] = per_group

    # Every unreverted touch as (journal_key, run_id).
    touches = {}
    for key, g in groups.items():
        for run_id, ents in g['batch_entries']:
            for e in ents:
                touches.setdefault(_revert_identity(e), []).append((key, run_id))

    conflicts = {}
    for key in groups:
        mine = touched.get(key, {})
        found = []
        for ident, name in sorted(mine.items()):
            pairs = touches.get(ident, [])
            my_first = min(run_id for jk, run_id in pairs if jk == key)
            if any(run_id > my_first for jk, run_id in pairs if jk != key):
                found.append({'kind': ident[0], 'local_id': ident[1], 'name': name})
        conflicts[key] = found
    return conflicts


def build_journal_summaries():
    """Assemble the per-journal summary payload for ``GET /api/revert/journals``.

    Each journal: title, change/batch counts, entity names, first/last
    applied timestamps, and ``conflicts`` (see :func:`compute_journal_conflicts`).
    Reverting a journal with conflicts is non-LIFO; the UI warns but does
    not block.
    """
    groups = revert_core.collect_journal_batches()
    conflicts = compute_journal_conflicts(groups)
    journals = []
    for key, g in groups.items():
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
                'conflicts': conflicts.get(key, []),
            }
        )
    return journals
