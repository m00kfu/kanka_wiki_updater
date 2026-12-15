"""Shared entity-name resolution and relation accessors.

Single home for the matching logic that was previously duplicated across
``sync/sync_engine.py``, ``sync/synopsis_generator.py``, ``cli/revert.py`` and
``review/web/__init__.py``.

Division of labour with ``core/mentions.py``:
- this module resolves **names** to entity ids (one name → one id);
- ``core/mentions.fuzzy_name_matches`` detects **which** entities are
  mentioned in free text (text → set of ids, with compound/possessive
  guards).  Different domain — keep them separate.

Two resolution entry points, on purpose:
- :func:`resolve_entity_name` — the full tiered strategy used when applying
  proposals to Kanka (wiki link → exact → substring → difflib fuzzy).
- :func:`exact_entity_match` — strict, case-insensitive exact match only.
  Used where silently binding to a near-miss entity would be wrong
  (attitude-delta lookup, regenerate route).

One dedup-filter matcher, also on purpose:
- :func:`is_known_entity` — "is this suggested name ALREADY a known entity?"
  (substring both directions + first-word fuzzy + accent-insensitive). Used
  to filter false-positive new-entity suggestions during ingest; distinct
  from resolution (name → id) and strict lookup.
"""

import difflib
import re
import sys
import unicodedata

from kanka_wiki_updater.core.debug import make_debug
from kanka_wiki_updater.core.mentions import KINDS_ALT

# Name-matching tunables for resolve_entity_name's tiered strategy.
# Deliberately NOT shared with mentions.py's fuzzy thresholds (0.84/0.7) or
# the relation-type ratios — different domains, tuned separately.
SUBSTRING_MIN_LENGTH = 5  # min needle length for the substring fallback (avoids matching short words like "orders")
FUZZY_MATCH_CUTOFF = 0.8  # difflib.get_close_matches ratio floor for the fuzzy fallback
FUZZY_MAX_CANDIDATES = 5  # n passed to difflib.get_close_matches


_debug = make_debug('ENTITY')


# ---------------------------------------------------------------------------
# Relation accessors (Kanka returns these as models or dicts depending on the
# endpoint — every call site needs the same tolerant extraction)
# ---------------------------------------------------------------------------


def rel_target(rel):
    """Extract the target_id from a Relation model or dict."""
    return getattr(rel, 'target_id', None) or (rel.get('target_id') if isinstance(rel, dict) else None)


def rel_owner(rel):
    """Extract the owner_id from a Relation model or dict."""
    return getattr(rel, 'owner_id', None) or (rel.get('owner_id') if isinstance(rel, dict) else None)


def rel_id(rel):
    """Extract the id from a Relation model or dict."""
    return getattr(rel, 'id', None) or (rel.get('id') if isinstance(rel, dict) else None)


def rel_fields(rel):
    """Extract the relation label + attitude from a Relation model or dict."""
    if rel is None:
        return None
    if isinstance(rel, dict):
        return {'relation': rel.get('relation'), 'attitude': rel.get('attitude')}
    return {'relation': getattr(rel, 'relation', None), 'attitude': getattr(rel, 'attitude', None)}


# ---------------------------------------------------------------------------
# Entity index building
# ---------------------------------------------------------------------------


def to_dict(obj):
    """Normalize a dict or SimpleNamespace-like object to a plain dict."""
    if isinstance(obj, dict):
        return obj
    try:
        return dict(vars(obj))
    except TypeError:
        # Fallback for objects that don't support vars() — return as-is.
        return obj  # type: ignore[return-value]


def build_entity_index(client):
    """One pass over characters + locations + organizations + creatures, keyed by
    entity_id (the cross-entity-type id used by relations and mentions).
    """
    index = {}
    for kind, get_fn in (
        ('character', client.get_characters),
        ('location', client.get_locations),
        ('organization', client.get_organizations),
        ('creature', client.get_creatures),
    ):
        try:
            rows = get_fn()
        except Exception as e:
            print(f'  [entity_match] build_entity_index: {kind}: ERROR — {e}', file=sys.stderr)
            continue
        for row in rows:
            d = to_dict(row)
            entry_text = d.get('entry', '') or ''
            rels = d.get('relations', []) or []
            name = (d.get('name') or '<UNKNOWN>').strip()
            index[d['entity_id']] = {
                'kind': kind,
                'local_id': d['id'],  # internal DB ID for API calls
                'entity_id': d['entity_id'],  # public wiki page number for [journal:N] tags
                'name': name,
                'entry': entry_text,
                'relations': list(rels),
            }
    return index


def build_name_map(index):
    """``{stripped-lowercase name: entity_id}`` for exact-match lookup.

    Rows without a usable name are skipped.
    """
    name_map = {}
    for eid, data in index.items():
        name = (data.get('name') or '').strip().lower()
        if name:
            name_map[name] = eid
    return name_map


def get_or_build_index(client, entity_index_cache):
    """Return ``(index_dict, name_map)`` from cache or build fresh.

    A ``dict`` cache (including the empty dict) triggers a fresh build; a
    ``(index, name_map)`` tuple is passed through unchanged.
    """
    if isinstance(entity_index_cache, dict):
        index = build_entity_index(client)
        name_map = build_name_map(index)
        _debug(f'  built entity index with {len(index)} entities')
        return index, name_map

    # Cache is a (index, name_map) tuple — use it directly
    return entity_index_cache


# ---------------------------------------------------------------------------
# Name resolution
# ---------------------------------------------------------------------------

_WIKI_LINK_RE = re.compile(rf'\[(?:{KINDS_ALT}):(\d+)')


def resolve_entity_name(client, name, entity_index_cache):
    """Resolve an entity name to its entity_id.

    Resolution strategy (in order):
      1. Parse Kanka wiki links like ``[organisation:9419438|Zhentarim]`` to
         extract a numeric entity_id and validate it against the index.
      2. Exact match (case-insensitive) via the pre-built name map.
      3. Substring match (case-insensitive).
      4. Fuzzy match via difflib.get_close_matches.

    Parameters
    ----------
    client : KankaClient
        API client (used only if cache is empty to build a fresh index).
    name : str
        The entity name or wiki link to resolve.
    entity_index_cache : dict | tuple
        A ``(index_dict, name_map)`` tuple from a previous call, or an empty
        dict ``{}`` to trigger a fresh index build.

    Returns
    -------
    int | None
        The Kanka entity_id, or None if resolution failed.
    """
    _debug(f'resolve_entity_name CALLED: {name!r} cache_has={bool(entity_index_cache)}')

    needle = name.strip().lower()

    # --- 1. Parse wiki link to extract entity_id ----------------------------
    wiki_match = _WIKI_LINK_RE.search(name)
    if wiki_match:
        candidate_eid = int(wiki_match.group(1))
        _debug(f"    parsed wiki link entity_id={candidate_eid} from '{name}'")
        index, name_map = get_or_build_index(client, entity_index_cache)
        if candidate_eid in index:
            _debug(f"    wiki link eid found in index -> '{index[candidate_eid]['name']}'")
            return candidate_eid

    # --- 2. Exact / substring / fuzzy match via cached/built index ----------
    index, name_map = get_or_build_index(client, entity_index_cache)
    _debug(f"    resolving '{name}' (needle={needle!r}), index has {len(index)} entities")

    # Exact match via pre-built map — always wins over fuzzy/substring
    if needle in name_map:
        eid = name_map[needle]
        _debug(f"    exact match found: '{index[eid]['name']}' -> eid={eid}")
        return eid

    # Substring fallback (case-insensitive)
    # Require at least SUBSTRING_MIN_LENGTH chars to avoid matching short words
    # like "orders" against unrelated names. For multi-word needles all words
    # must appear in order inside the candidate.
    needle_words = needle.split()
    candidates = []
    for data in index.values():
        lower_name = data['name'].lower()
        if len(needle) < SUBSTRING_MIN_LENGTH:
            continue
        if needle not in lower_name:
            continue
        # Multi-word: every word must appear in order (not just as a substring of another word)
        if len(needle_words) > 1:
            pos = -1
            ok = True
            for nw in needle_words:
                idx = lower_name.find(nw, pos + 1)
                if idx == -1:
                    ok = False
                    break
                # Verify word boundary — the match must not be inside a longer word
                before_ok = idx == 0 or lower_name[idx - 1] in (' ', "'")
                after_idx = idx + len(nw)
                after_ok = after_idx >= len(lower_name) or lower_name[after_idx] in (' ', "'")
                if not (before_ok and after_ok):
                    ok = False
                    break
                pos = after_idx
            if not ok:
                continue
        candidates.append(data['name'])
    _debug(f"    substring candidates for '{name}': {candidates[:5]}")
    if len(candidates) == 1:
        eid = next(eid for eid, data in index.items() if data['name'] == candidates[0])
        _debug(f"    single substring match: '{candidates[0]}' -> eid={eid}")
        return eid

    # Fuzzy fallback — try Levenshtein distance via difflib (raised cutoff)
    entity_names = list(index.values())
    matches = difflib.get_close_matches(
        needle, [d['name'].lower() for d in entity_names], n=FUZZY_MAX_CANDIDATES, cutoff=FUZZY_MATCH_CUTOFF
    )
    _debug(f'    difflib candidates: {[d["name"] for d in entity_names[:10]]}')
    if matches:
        _debug(f"    fuzzy match candidates for '{name}': {matches[:3]}")
        for eid, data in index.items():
            if data['name'].lower() == matches[0]:
                _debug(f"    fuzzy resolved '{name}' -> '{data['name']}' (eid={eid})")
                return eid

    if not candidates and not matches:
        _debug(
            f"    no match at all for '{name}' — index has {len(index)} entities, "
            f'names include: {[d["name"] for d in entity_names[:10]]}'
        )

    return None


def exact_entity_match(name, index):
    """Find an entity's ID by name using the entity index.

    Strict, case-insensitive exact match — no substring or fuzzy fallback.
    Used where silently binding to a near-miss entity would be wrong
    (attitude-delta lookup, regenerate route).

    Returns ``None`` for empty/blank names and when no entity matches.
    """
    needle = (name or '').strip().lower()
    if not needle:
        return None
    for eid, data in index.items():
        if (data.get('name') or '').strip().lower() == needle:
            return eid
    return None


# Dedup-filter tunables for is_known_entity.  Deliberately separate from the
# resolution tunables above — the dedup filter trades precision for recall
# (a false positive only costs a re-proposed name, a false negative silently
# drops a real entity), so its thresholds are tuned independently.
KNOWN_NAME_SHORT_THRESHOLD = 4  # skip substring/fuzzy known-name checks for shorter names
KNOWN_NAME_FUZZY_RATIO = 0.65  # first-word fuzzy-match ratio for known-name dedup


def is_known_entity(name: str, known_names: list[str]) -> bool:
    """Return True if *name* is already an existing entity (exact/substring/fuzzy).

    Used to filter false-positive new-entity suggestions from the LLM.  Short
    names (< 4 characters) skip substring and fuzzy checks to avoid matching
    common words against many candidate names.

    Uses unicodedata.NFKD decompose + ASCII ignore for accent-insensitive
    comparison so "Jose" matches "José".
    """
    if not name:
        return False

    # --- exact, case-insensitive match -----------------------------------
    lower_known = {n.lower().strip() for n in known_names}
    if name.lower().strip() in lower_known:
        return True

    def _accent_strip(text: str) -> str:
        return unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode()

    suggestion_normalized = _accent_strip(name.strip())
    suggestion_lower = suggestion_normalized.lower()

    for raw_known in known_names:
        known_stripped = raw_known.strip()
        known_normalized = _accent_strip(known_stripped)
        known_lower = known_normalized.lower()

        if not known_lower:
            continue

        # --- substring checks --------------------------------------------
        if len(name) >= KNOWN_NAME_SHORT_THRESHOLD and known_lower.find(suggestion_lower) != -1:
            return True  # suggestion is a substring of a known name

        if len(known_stripped) >= KNOWN_NAME_SHORT_THRESHOLD and suggestion_lower.find(known_lower) != -1:
            return True  # known name is a substring of the suggestion

        # --- fuzzy first-word match --------------------------------------
        if len(name) < KNOWN_NAME_SHORT_THRESHOLD:
            continue  # skip for short names to avoid false positives

        sugg_first = suggestion_normalized.split()[0] if suggestion_normalized.split() else ''
        know_first = known_normalized.split()[0] if known_normalized.split() else ''

        if sugg_first and know_first:
            ratio = difflib.SequenceMatcher(None, sugg_first, know_first).ratio()
            if ratio > KNOWN_NAME_FUZZY_RATIO:
                return True

    return False
