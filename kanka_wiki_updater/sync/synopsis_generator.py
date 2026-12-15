"""Shared synopsis generation logic for the sync ingest pipeline and review web UI.

This module extracts the common LLM-driven synopsis update pipeline so that
the sync ingest pipeline (batch journal processing) and the review web UI
(one-off regeneration) call a single implementation instead of duplicating
prompt construction, response parsing, paragraph normalisation, and change
comparison logic.

Public API
----------
* ``build_synopsis_proposal(entity_id, entity, journal, index, ...)`` — the
  shared entry point for synopsis proposals: runs the LLM calls, parses and
  validates the response, and returns a queue-ready proposal (synopsis +
  relation changes).  Imported directly by ``sync.ingest_journal`` and by the
  review web UI's regenerate route.
* ``regenerate_proposal(client, proposal, ...)`` — re-runs proposal generation
  for an existing queue proposal (used by the review web UI's regenerate
  button).
* ``build_entity_index(client)`` — re-exported from ``core.entity_match``:
  one-pass index of all entities keyed by entity_id (characters, locations,
  organizations, creatures).
* ``relation_summary(relations, index)`` — human-readable summary for prompts.
"""

import difflib
import logging
import re
import unicodedata

from kanka_wiki_updater.core import config
from kanka_wiki_updater.core.entity_match import (
    build_entity_index,
    exact_entity_match,
    rel_target,
    to_dict,
)
from kanka_wiki_updater.core.mentions import (
    JOURNAL_LINK_RE,
    KINDS_ALT,
    normalize_text,
    strip_html,
)
from kanka_wiki_updater.core.prompts import (
    NEW_ENTITY_SYSTEM_PROMPT,
    NEW_ENTITY_USER_PROMPT_TEMPLATE,
    RELATION_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
    USER_PROMPT_TEMPLATE,
)
from kanka_wiki_updater.core.text_utils import looks_truncated
from kanka_wiki_updater.llm.client import LLMError, chat_json
from kanka_wiki_updater.sync.proposals import (
    LLMErrorStub,
    Proposal,
    RelationChange,
    build_journal_url,
    is_llm_error_stub,
)
from kanka_wiki_updater.sync.sync_events import (
    PROPOSAL_STATUS_PENDING,
    PROPOSAL_TYPE_NEW_ENTITY,
    PROPOSAL_TYPE_UPDATE,
    PROPOSAL_TYPES,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Tunable thresholds (audit L3).  Deliberately NOT unified with the fuzzy
# ratios in core/entity_match.py or core/mentions.py — different domains,
# tuned separately; changing one must not silently change another.
# ---------------------------------------------------------------------------

JOURNAL_NAME_MAX_LENGTH = 120  # journal "names" longer than this are entry-body pastes, not names
INFO_LOSS_THRESHOLD = 0.65  # new text < 65% of previous length → flag as potentially truncated
KNOWN_NAME_SHORT_THRESHOLD = 4  # skip substring/fuzzy known-name checks for shorter names
KNOWN_NAME_FUZZY_RATIO = 0.65  # first-word fuzzy-match ratio for known-name dedup
REGEN_TOKEN_MULTIPLIER = 2  # regeneration calls get 2x the normal token budget

# ---------------------------------------------------------------------------
# Journal text annotation
# ---------------------------------------------------------------------------

_JOURNAL_REF_OPEN = '[journal:'
_JOURNAL_REF_CLOSE_RE = re.compile(r'\[/journal\]\s*$')


def _annotate_journals(text, journal_id, display_name=None):
    """Insert [journal:N|Name] markers at paragraph boundaries so the LLM can
    attribute facts back to their source session note.

    Each content block in *text* gets wrapped with opening/closing tags so
    rule-4 of the prompt preserves them verbatim in the LLM output.

    Parameters
    ----------
    text : str
        The journal entry text (HTML already stripped, old journal links removed).
    journal_id : str or int
        The Kanka entity_id for the [journal:N] tag.
    display_name : str, optional
        Human-readable session name.  When present tags are written as
        ``[journal:N|Name]`` so the LLM sees and echoes back the full format,
        which means existing synopses keep their citation tags across regenerations.
    """
    if not journal_id or not text:
        return text
    # Wrap the name in HTML <i> tags so it renders as *italic* in Kanka.
    name_part = f'|<i>{display_name}</i>' if display_name else ''
    tag_open = f'{_JOURNAL_REF_OPEN}{journal_id}{name_part}]'
    parts = re.split(r'(\n+)', text)
    result = []
    first_block = True
    for part in parts:
        stripped = part.strip()
        if not stripped:
            result.append(part)
            continue
        is_list_item = bool(re.match(r'^\s*[-*\u2022]|\d+\.\s', part))
        if first_block and not is_list_item:
            result.append(f'{tag_open}{part}')
            first_block = False
        elif not is_list_item:
            # Close the previous block, open a new one — this gives each
            # paragraph its own [journal:N|Name]…[/journal] wrapper so the
            # LLM can visually distinguish which paragraphs carry new info.
            result.append(f'[/journal]\n{tag_open}')
            result.append(part)
        else:
            result.append(part)
    return ''.join(result) + '[/journal]'


# ---------------------------------------------------------------------------
# Entity index helpers (re-exported for the ingest pipeline and review_web)
# ---------------------------------------------------------------------------


def relation_summary(relations, index):
    """Build a human-readable summary of an entity's relations for use in LLM prompts."""
    if not relations:
        return '(none on record)'
    lines = []
    for rel in relations:
        target_id = rel.get('target_id')
        other_id = target_id if target_id and target_id in index else rel.get('owner_id')
        other = index.get(other_id)
        name = other['name'] if other else f'entity #{other_id}'
        rel_name = rel.get('relation', '')
        attitude = rel.get('attitude')
        lines.append(f'- {rel_name} -> {name} (attitude: {attitude})')
    return '\n'.join(lines)


# ---------------------------------------------------------------------------
# Core synopsis proposal builder
# ---------------------------------------------------------------------------


# Appended to the user prompt when regenerating a proposal for an entity the
# LLM skipped during ingest ("gentle force"): propose even minor updates if
# the entity is meaningfully involved; skip only if truly absent.
_REVIEWER_OVERRIDE_NOTE = (
    '\n\nREVIEWER OVERRIDE: The campaign reviewer has flagged this entity as one '
    'they believe should receive a synopsis update from this journal. If the '
    'entity is meaningfully involved in or affected by the events below, propose '
    'an update even if the changes are minor. Only return the current synopsis '
    'unchanged if the entity is truly absent from, or completely unaffected by, '
    'this journal.'
)

# Stricter variant used when regenerating an entity that has NO synopsis yet
# (newly introduced characters): the generic note loses to the system prompt's
# strict Rule 1 relevance filter, so this variant explicitly overrides Rule 1
# for this entity and asks for an initial synopsis from any mention.
_REVIEWER_OVERRIDE_NOTE_NO_SYNOPSIS = (
    '\n\nREVIEWER OVERRIDE (this entity has no synopsis yet): The campaign '
    'reviewer has flagged this entity as one that should receive an initial '
    "synopsis from this journal. This explicitly overrides Rule 1's strict "
    'relevance filter for this entity: if the session note mentions the entity '
    'in ANY way — even a brief introduction or a passing mention — write a '
    'short initial synopsis paragraph capturing only what the journal '
    'establishes about them (who they are, where they were seen, what they did '
    'or said, with whom). Do not return an empty updated_entry unless the '
    "entity's name does not appear in the session note at all. Still obey "
    'Rule 4 (no inventions): never add facts the journal does not state.'
)


# Matches ID-only entity links like [character:9851063] (no |Display text).
# Links that already carry display text do NOT match, because the regex
# requires ']' immediately after the digits.
_ENTITY_LINK_ID_ONLY_RE = re.compile(rf'\[({KINDS_ALT}):(\d+)\]')


def _resolve_entity_links(text, index):
    """Expand ID-only entity links to include their display name.

    Journals sometimes reference entities without display text
    (``[character:9851063]`` instead of ``[character:9851063|Wigluf]``).
    Without expansion the LLM never sees the entity's name in the session
    text and honestly reports "no mention" — even though the link is right
    there.  ``index`` is the entity_id-keyed mapping from
    ``build_entity_index``.
    """
    if not text or not index:
        return text

    def _expand(match):
        kind, eid = match.group(1), match.group(2)
        ent = index.get(int(eid))
        if ent is None:
            ent = index.get(eid)
        name = ent.get('name') if isinstance(ent, dict) else None
        if name and name != '<UNKNOWN>':
            return f'[{kind}:{eid}|{name}]'
        return match.group(0)

    return _ENTITY_LINK_ID_ONLY_RE.sub(_expand, text)


def _build_prompts(entity_id, entity, journal, index, display_name_map=None, known_types_list='', force=False):
    """Build annotated session text and formatted user prompt for the LLM.

    Parameters
    ----------
    known_types_list : str, optional
        Human-readable list of known relation types for this campaign.
        Passed into ``USER_PROMPT_TEMPLATE`` so the LLM can prefer existing types.

    Returns ``(session_text, user_prompt)`` or ``(None, None)`` if the journal
    entry is empty after stripping HTML.
    """
    # Handle both dict and SimpleNamespace (from test mocks).
    if not isinstance(journal, dict):
        journal = dict(vars(journal))

    raw_text = strip_html(journal.get('entry', '') or '')
    if not raw_text.strip():
        return None, None

    # Strip old journal links before annotating — prevents corruption when the
    # old entry already has [journal:N|...] tags from previous sessions.
    clean_raw_text = JOURNAL_LINK_RE.sub('', raw_text) if raw_text else raw_text
    # Expand ID-only entity links so the LLM can see which entities are
    # mentioned — newly created entities are sometimes linked without
    # display text, which would otherwise read as "not mentioned".
    clean_raw_text = _resolve_entity_links(clean_raw_text, index)
    # Use the public-facing wiki page number (entity_id) for [journal:N] tags
    # so citations point to the source journal's shareable URL, not the internal DB ID.
    _journal_ref = str(journal.get('entity_id') or journal.get('id') or '')
    raw_name = journal.get('name') or ''
    # Kanka can return empty strings, whitespace-only values, or (rarely)
    # large chunks of the entry body as "name".  Fall back to a short session
    # reference when the name looks suspicious.
    _name_suspicious = not raw_name.strip() or len(raw_name) > JOURNAL_NAME_MAX_LENGTH
    display_name = f'Session {_journal_ref}' if _name_suspicious else raw_name
    session_text = _annotate_journals(clean_raw_text, _journal_ref, display_name=display_name)

    # Build a map so post-processing can re-inject <i> tags if the LLM
    # strips them from its response.
    if display_name_map is not None:
        display_name_map[_journal_ref] = display_name

    user_prompt = USER_PROMPT_TEMPLATE.format(
        name=entity['name'],
        entity_kind=entity['kind'],
        current_entry=strip_html(entity['entry']) or '(no synopsis yet)',
        journal_name=journal.get('name') or 'Session note',
        journal_date=journal.get('date') or journal.get('created_at', '') or '',
        session_text=session_text,
        known_types_list=known_types_list if known_types_list else '(not yet tracked — run sync to discover types)',
    )
    if force:
        _has_synopsis = bool(strip_html(entity.get('entry') or '').strip())
        user_prompt += _REVIEWER_OVERRIDE_NOTE if _has_synopsis else _REVIEWER_OVERRIDE_NOTE_NO_SYNOPSIS
    return session_text, user_prompt


# Journal tags look like [journal:N|Name] at the start of a paragraph.  Name
# may contain nested Kanka references like [location:...|...] so we can't use
# [^]]* — find the opening marker, then scan for the balanced closing ].
def _split_journal_tag(s):
    """Split a leading ``[journal:N|Name]`` (or bare ``[journal:N]``) tag.

    Returns ``(journal_id, name, end_idx)`` where *name* is ``None`` for
    bare tags and *end_idx* is the index just past the closing ``]``
    (so ``s[:end_idx]`` is the full tag, ``s[end_idx:]`` the remainder);
    ``None`` if *s* doesn't start with a well-formed journal tag.
    Names may contain nested brackets (e.g. ``[location:N|...]``), so the
    closing bracket is found by depth counting, not regex.
    """
    if not s.startswith('[journal:'):
        return None
    rest = s[len('[journal:') :]  # e.g. '123|Some text [loc:...|...] more'
    pipe_idx = rest.find('|')
    if pipe_idx < 0:
        # bare [journal:N] — id runs up to the first ']'
        close = rest.find(']')
        if close < 0:
            return None
        journal_id = rest[:close]
        if not journal_id.isdigit():
            return None
        return journal_id, None, len('[journal:') + close + 1
    journal_id = rest[:pipe_idx]
    if not journal_id.isdigit():
        return None
    after_pipe = rest[pipe_idx + 1 :]  # e.g. 'Name [loc:...|...] more'
    # find the matching closing ] by counting nested brackets
    depth = 0
    for i, ch in enumerate(after_pipe):
        if ch == '[':
            depth += 1
        elif ch == ']':
            if depth == 0:
                # ']' sits at stripped-index len('[journal:') + pipe_idx + 1 + i
                return journal_id, after_pipe[:i], len('[journal:') + pipe_idx + 2 + i
            depth -= 1
    return None


def _normalize_proposed(raw_proposed):
    """Collapse single newlines to spaces while preserving paragraph breaks.

    The LLM echoes ``\\n`` from ``<br>``-converted prompt text; collapse those
    to spaces while keeping double-newline boundaries intact so synopsis
    paragraphs are not lost.
    """
    if not raw_proposed:
        return ''
    _NBSP = '\x00\x01'  # no-break-paragraph placeholder
    proposed_text = raw_proposed.replace('\n\n', _NBSP).replace('\n', ' ')
    proposed_text = re.sub(r' +', ' ', proposed_text)
    proposed_text = proposed_text.replace(_NBSP, '\n\n')

    # Normalize whitespace within paragraphs but preserve \\n\\n paragraph breaks.
    parts = proposed_text.split('\n\n')
    return '\n\n'.join(' '.join(p.split()) for p in parts if p.strip())


def _inject_journal_italics(text, display_name_map):
    """Ensure [journal:N|Name] tags use <i> markup around the display name.

    The prompt wraps names in ``<i>Name</i>``, but the LLM may strip those
    HTML tags when echoing back. This walks through paragraphs and injects
    ``<i>``/``</i>`` into any journal tag whose ID is in *display_name_map*
    and which currently lacks them.

    Existing synopses with [journal:N|OldName] from previous sessions that
    don't have <i> tags are left alone (their IDs won't be in the map).
    """
    if not text or not display_name_map:
        return text

    paragraphs = text.split('\n\n')
    result = []
    for para in paragraphs:
        stripped = para.lstrip()
        prefix_spaces = para[: len(para) - len(stripped)]  # leading whitespace
        parsed = _split_journal_tag(stripped)
        if parsed is None or parsed[1] is None:
            # No tag, or a bare [journal:N] — nothing to italicize.
            result.append(para)
            continue
        journal_id, name, end_idx = parsed
        name = name.strip()
        # Check if already has <i> tags around the name
        expected_with_i = f'<i>{name}</i>'
        if expected_with_i in stripped:
            result.append(para)  # already formatted
            continue
        # Look up canonical display name for this journal ID
        if journal_id not in display_name_map or display_name_map[journal_id] != name:
            result.append(para)  # different session — leave as-is
            continue
        # Inject <i> tags: rebuild tag as [journal:N|<i>Name</i>];
        # end_idx is the index just past the closing ']' in *stripped*.
        new_para = prefix_spaces + '[journal:' + journal_id + '|<i>' + name + '</i>]' + stripped[end_idx:]
        result.append(new_para)

    return '\n\n'.join(result)


_JOURNAL_TAG_CLOSE_RE = re.compile(
    r'(\[/journal\]|</i>\])'  # closing bracket (bare or </i>]</i>)
    r'\s*'
    r'(?=[^\s])',  # only when followed by non-whitespace
    re.DOTALL,
)


def _ensure_trailing_space_after_journal_tags(text):
    """Ensure exactly one space after every journal citation tag.

    Normalises ``[journal:N|<i>Name</i>]New content`` →
    ``[journal:N|<i>Name</i>] New content`` — inserting a single space when
    needed, collapsing any existing whitespace to exactly one.

    Only touches journal citation tags; other link types like
    ``[location:42|Waterdeep]`` are left untouched.
    """
    if not text:
        return text
    return _JOURNAL_TAG_CLOSE_RE.sub(r'\1 ', text)


def _deduplicate_journal_tags(text):
    """Collapse duplicate [journal:N|...] tags in the LLM output.

    The prompt annotates *every* paragraph with [journal:N|Name]…[/journal],
    so the LLM often echoes back multiple identical tags across paragraphs.
    This walks through contiguous blocks of tagged paragraphs and keeps only
    the first tag per block.  Old untagged content between blocks resets the
    context, so a later re-appearance of the same session ID (e.g., new info
    mixed into old content) is preserved.

    Existing synopses may already contain [journal:N|OldName] from previous
    sessions; those are preserved because they appear in their own block.
    """
    if not text:
        return text

    paragraphs = text.split('\n\n')
    # Maps a block's starting index to the journal ID of its first tag.
    block_journal_id: int | None = None
    result = []

    for para in paragraphs:
        stripped = para.lstrip()
        parsed = _split_journal_tag(stripped)
        if parsed is not None:
            journal_id, _name, end_idx = parsed
            rest = stripped[end_idx:]
            prefix = para[: len(para) - len(stripped)]  # leading whitespace
            if block_journal_id == journal_id:
                # Duplicate tag within the same contiguous tagged block.
                clean = _JOURNAL_REF_CLOSE_RE.sub('', rest).rstrip()
                result.append(f'{prefix}{clean}')
            else:
                block_journal_id = journal_id
                result.append(para)
        else:
            block_journal_id = None  # untagged / closing paragraph resets the block
            result.append(para)

    return '\n\n'.join(result)


# ---------------------------------------------------------------------------
# Attitude delta helpers (LLM-derived sentiment changes for relations)
# ---------------------------------------------------------------------------


def _get_current_attitude(entity_relations: list, target_id: int) -> int | None:
    """Find the current attitude score for a relation targeting *target_id*.

    Returns ``None`` if no matching relation exists (new relationship).
    """
    for rel in entity_relations:
        if rel_target(rel) == target_id:
            return rel.get('attitude')
    return None


def _generate_reciprocals(relation_changes: list[dict], owner_name: str) -> list[dict]:
    """Generate reciprocal entries for each relation change.

    For every entry in *relation_changes*, adds a mirror entry with owner/target swapped.
    Uses inverse label mapping for asymmetric types (parent<->child) and same label for
    symmetric/unknown.

    Returns a new list with original entries first, then their reciprocals appended.
    """
    from .relation_types import get_inverse_label  # avoid circular at module load

    result = []
    for rc in relation_changes:
        action = (rc.get('action') or '').strip().lower()
        if action not in ('create', 'update'):
            # Don't generate reciprocals for deletes.
            result.append(dict(rc))
            continue

        target_name = rc.get('target_name', '')
        relation_label = (rc.get('relation') or '').strip()

        if not target_name or not relation_label:
            result.append(dict(rc))
            continue

        # Determine the inverse label for the reciprocal direction.
        inverse_label = get_inverse_label(relation_label)

        reciprocal = {
            'action': action,  # LLM says create -> reciprocal is also create (downstream converts to update if needed)
            'target_name': owner_name,  # the entity being updated becomes the target of the reciprocal
            'relation': inverse_label,
            'owner_name': rc.get('target_name'),  # original target owns this reciprocal relation
            'attitude_delta': rc.get('attitude_delta'),
            'reason': f'Reciprocal of: {rc.get("reason", "")}',
        }

        # For attitude: reciprocals inherit the computed absolute attitude from the original.
        if 'attitude' in rc:
            reciprocal['attitude'] = rc['attitude']

        result.append(dict(rc))  # original first
        result.append(reciprocal)  # then reciprocal

    return result


def compute_new_attitude(current_score: int | None, delta: int) -> int:
    """Add a sentiment delta to an existing Kanka attitude score and clamp.

    Parameters
    ----------
    current_score : int or None
        The entity's current attitude toward the target (Kanka scale -100…+100),
        or ``None`` if no prior relation exists.
    delta : int
        The LLM-derived change to apply.

    Returns
    -------
    int
        The new clamped score in [-100, 100]. If *current_score* is None,
        returns the delta as-is (clamped).
    """
    if current_score is None:
        current_score = 0  # neutral baseline for new relations

    return max(-100, min(100, current_score + delta))


# ---------------------------------------------------------------------------
# Named pipeline steps for build_synopsis_proposal
# (extracted so each step is unit-testable without mocking chat_json)
# ---------------------------------------------------------------------------


def _annotate_type_status(rc: dict, tracker) -> dict:
    """Return a copy of *rc* with ``_type_status`` and ``similar_types`` filled in.

    Single-relation analogue of ``RelationTypeTracker.enrich_proposals``
    (``sync/relation_types.py``), which does the same enrichment per proposal
    on queue load.  Entries that already carry ``_type_status`` pass through
    unchanged (idempotent).

    Outcomes:
      * ``tracker is None``            → ``'unknown'`` (no tracker to validate against).
      * known (or empty) label         → ``'known'``, no suggestions.
      * unknown non-empty label        → ``'new_suggested'`` + fuzzy suggestions.
    """
    out = dict(rc)
    if '_type_status' in out:
        return out
    if tracker is None:
        out['_type_status'] = 'unknown'
        out['similar_types'] = []
        return out

    label = (rc.get('relation') or '').strip()
    if label and tracker.is_known(label):
        out['_type_status'] = 'known'
        out['similar_types'] = []
    elif label:
        out['_type_status'] = 'new_suggested'
        out['similar_types'] = tracker.suggest_similar(label)
    else:
        out['_type_status'] = 'known'
        out['similar_types'] = []
    return out


def _detect_info_loss(proposed_text: str, entity: dict) -> tuple[str, bool]:
    """Compare *proposed_text* against the entity's previous entry.

    Detects when the LLM output is significantly shorter than the input, which
    often means information was lost (summarized/condensed instead of
    preserved).  The caller uses the flag so the review UI can warn the human
    reviewer.

    Returns
    -------
    tuple[str, bool]
        ``(previous_text, is_potentially_truncated)`` — *previous_text* is the
        citation-stripped prior entry (falling back to the verbatim text when
        stripping empties it), so length comparisons aren't skewed by
        ``[journal:N|...]`` tags.
    """
    _prev_raw = entity.get('entry', '') or ''
    _prev_stripped = JOURNAL_LINK_RE.sub('', _prev_raw)
    previous_text = _prev_stripped if _prev_stripped.strip() else _prev_raw

    is_potentially_truncated = len(proposed_text) < INFO_LOSS_THRESHOLD * len(previous_text)
    return previous_text, is_potentially_truncated


def _apply_attitude_deltas(relation_changes: list[dict], entity: dict, index: dict) -> None:
    """Convert each create/update entry's ``attitude_delta`` into an absolute ``attitude``.

    Mutates *relation_changes* in place.  The transient ``attitude_delta`` field
    is popped from the output.  Entries without a delta keep their attitude
    unset (backward compat — downstream leaves the relation's attitude as-is).

    If ``target_name`` doesn't resolve in the index but a delta was provided:
      * for "create": apply the delta from baseline 0 (new relation);
      * for "update": still apply it — the LLM may have misspelled the name;
        the reviewer can correct it in the UI.
    """
    for rc in relation_changes:
        action = (rc.get('action') or '').strip().lower()
        if action not in ('create', 'update'):
            continue

        delta = rc.pop('attitude_delta', None)  # transient field, remove from output
        if delta is None:
            continue  # LLM didn't provide a delta — leave attitude as-is (backward compat)

        target_name = rc.get('target_name', '')
        entity_relations = entity.get('relations') or []
        target_id = exact_entity_match(target_name, index)
        current_score = _get_current_attitude(entity_relations, target_id) if target_id else None

        rc['attitude'] = compute_new_attitude(current_score, delta)


def _validate_relation_changes(raw_rels: list[dict], tracker, entity: dict, index: dict) -> list[RelationChange]:
    """Full relation sub-pipeline for a proposal's raw LLM relation output.

    Steps: annotate each raw entry with ``_type_status`` → apply attitude
    deltas → generate reciprocal (mirror-direction) entries → annotate the
    reciprocals (they inherit nothing from their originals; asymmetric
    inverses need their own lookup).
    """
    validated = [_annotate_type_status(rc, tracker) for rc in raw_rels]

    _apply_attitude_deltas(validated, entity, index)

    # For each owner->target relation, create a target->owner mirror entry.
    # Asymmetric types (parent<->child) use inverse labels; symmetric/unknown use same label.
    validated = _generate_reciprocals(validated, entity['name'])

    # Enrich reciprocal entries with _type_status (originals are already done).
    if tracker:
        validated = [_annotate_type_status(rc, tracker) for rc in validated]
    return validated


def build_synopsis_proposal(
    entity_id, entity, journal, index, max_tokens=None, relation_tracker=None, force=False
) -> Proposal | LLMErrorStub | None:
    """Build a synopsis update proposal for an entity based on a single journal entry.

    This is the shared core used by both the sync ingest pipeline
    (``ingest_journal``) and :func:`regenerate_proposal`.  Makes **two** focused LLM calls:
    one for synopsis editing (SYSTEM_PROMPT) and one for relation extraction
    (RELATION_SYSTEM_PROMPT).

    Parameters
    ----------
    entity_id : int or str
        The Kanka entity_id (cross-entity-type id).
    entity : dict
        Must have keys ``name``, ``kind``, ``entry``, ``local_id``.
    journal : dict
        A journal entry from the Kanka API with at least ``id``, ``name``, ``entry``.
    index : dict
        The full entity index (for relation resolution).
    max_tokens : int, optional
        Override for LLM max tokens.  If omitted the default config value is used.
    relation_tracker : RelationTypeTracker | None, optional
        If provided, known relation types are injected into prompts and proposed
        relation labels are validated against them.
    force : bool, optional
        If True, append a reviewer-override note to the prompt asking the LLM
        to propose even minor updates (used when regenerating entities that
        were skipped during ingest).  Still returns ``None`` if the LLM
        considers the entity truly unaffected.

    Returns
    -------
    Proposal | LLMErrorStub | None
        A proposal dict ready to be queued, an LLM-error stub
        (``{'_llm_error': ...}`` — detect with
        :func:`proposals.is_llm_error_stub`), or ``None`` when no meaningful
        change was detected.
    """
    # Build known-types list for the prompt
    known_types_list = '\n'.join(f'  - {t}' for t in relation_tracker.get_sorted_labels()) if relation_tracker else ''

    display_name_map: dict[str, str] = {}
    _session_text, user_prompt = _build_prompts(
        entity_id,
        entity,
        journal,
        index,
        display_name_map=display_name_map,
        known_types_list=known_types_list,
        force=force,
    )
    if user_prompt is None:
        return None

    # Normalize to dict for downstream .get() calls (tests use SimpleNamespace).
    if not isinstance(journal, dict):
        journal = dict(vars(journal))

    # ── Call 1: Synopsis generation ────────────────────────────────
    try:
        synopsis_result = chat_json(SYSTEM_PROMPT, user_prompt, max_tokens=max_tokens)
    except LLMError as e:
        logger.warning('LLM error for %s: %s', entity['name'], e)
        return {'_llm_error': str(e)}
    except Exception as e:
        # Catch broadly — a bad response from the model, network hiccup, etc.
        logger.exception('Error calling LLM for %s: %s', entity['name'], e)
        return {'_llm_error': str(e)}

    # ── Call 2: Relation extraction (independent of synopsis result) ─
    if config.GENERATE_RELATIONS:
        try:
            relation_result = chat_json(RELATION_SYSTEM_PROMPT, user_prompt, max_tokens=max_tokens)
        except LLMError as e:
            logger.warning('LLM error for %s (relations): %s', entity['name'], e)
            # Don't fail the whole proposal — relations are optional.
            relation_result = {}
        except Exception as e:
            logger.exception('Error calling LLM for %s (relations): %s', entity['name'], e)
            relation_result = {}

    raw_proposed = synopsis_result.get('updated_entry', '') or entity['entry']
    # The LLM handles all [journal:N|...] tag insertion and preservation via
    # its system-prompt rules (prompts.py Rule 7). Pass through as-is.
    proposed_text = _normalize_proposed(raw_proposed)
    proposed_text = _deduplicate_journal_tags(proposed_text)
    # Insurance: re-inject <i> tags if the LLM stripped them from its response.
    proposed_text = _inject_journal_italics(proposed_text, display_name_map)
    # Ensure exactly one space after every journal citation tag (catches both
    # bare ] from deduplication and </i>] from italic injection).
    proposed_text = _ensure_trailing_space_after_journal_tags(proposed_text)

    # ── Step: detect info loss ────────────────────────────────────
    # Compares normalized proposed text against the citation-stripped prior
    # entry (see _detect_info_loss); the flag feeds the review-UI warning.
    _prev_raw = entity.get('entry', '') or ''
    previous_text, is_potentially_truncated = _detect_info_loss(proposed_text, entity)

    no_text_change = normalize_text(proposed_text) == normalize_text(previous_text)
    if no_text_change:
        if force:
            # Diagnostic: forced regenerations should not fail silently.
            # (warning level so the note stays visible without log config.)
            _summary = (synopsis_result.get('change_summary') or '').strip()
            _detail = f' — LLM said: "{_summary}"' if _summary else ''
            logger.warning('Force-regen for %s: LLM returned no change%s', entity['name'], _detail)
        return None  # model decided nothing meaningfully changed

    # ── Step: truncation / info-loss flags ─────────────────────────
    # Computed once here and used directly in the return dict (previously
    # written into synopsis_result and then recomputed — single source now).
    change_summary = synopsis_result.get('change_summary', '')
    truncated = synopsis_result.get('truncated', False) or '[TRUNCATED:' in (change_summary or '')
    # Internal flag for review.py: output looks condensed and the LLM didn't
    # already self-report truncation.
    info_loss_warning = is_potentially_truncated and not truncated

    # ── Step: relation validation / attitudes / reciprocals ────────
    # Parse relation_changes from the *separate* relation LLM call and run the
    # full sub-pipeline (_validate_relation_changes).
    if config.GENERATE_RELATIONS:
        validated_rels = _validate_relation_changes(
            relation_result.get('relation_changes') or [], relation_tracker, entity, index
        )
    else:
        validated_rels = []

    return {
        'proposal_type': PROPOSAL_TYPE_UPDATE,
        'entity_id': entity_id,
        'entity_kind': entity['kind'],
        'entity_local_id': entity['local_id'],
        'entity_name': entity['name'],
        'source_journal': journal.get('name'),
        '_journal_id': journal['id'],
        '_source_journal_url': build_journal_url(journal['id']),
        'previous_entry': previous_text,
        # Verbatim pre-sync Kanka text (citation tags included). The stripped
        # ``previous_entry`` above feeds the UI diff / info-loss detection;
        # the revert tooling must restore THIS, or citations get wiped.
        'previous_entry_full': _prev_raw,
        'proposed_entry': proposed_text,
        'change_summary': change_summary,
        'relation_changes': validated_rels,
        'uncertain': synopsis_result.get('uncertain', []),
        'truncated': truncated,
        '_info_loss_warning': info_loss_warning,
        'status': PROPOSAL_STATUS_PENDING,
    }


def _is_known_entity(name: str, known_names: list[str]) -> bool:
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


# ---------------------------------------------------------------------------
# Regeneration (used by review_web and future TUI)
# ---------------------------------------------------------------------------


def regenerate_proposal(client, proposal, force=False, relation_tracker=None):
    """Re-run a truncated update or new-entity proposal through the LLM with higher token limits.

    For **update** proposals: fetches fresh data from Kanka (source journal + current entity
    state), then calls ``build_synopsis_proposal()`` with 2x max_tokens.

    For **new_entity** proposals: re-calls the new-entity LLM prompt using the source journal,
    producing a fresh draft synopsis for the proposed entity.

    Parameters
    ----------
    client : KankaClient
        Authenticated API client.
    proposal : dict
        A pending-change entry (must be 'update' or 'new_entity' type, must have _journal_id).
    force : bool
        If True, return the result even when no meaningful change was detected.
    relation_tracker : RelationTypeTracker | None, optional
        If provided, known relation types are injected into prompts and proposed
        relation labels are validated against them.

    Returns
    -------
    dict
        Success:  {'ok': True, 'proposed_entry': str, 'change_summary': str,
                   'uncertain': list, 'truncated': bool}
        Failure:  {'ok': False, 'error': str}
    """
    # --- Validate proposal type -------------------------------------------
    ptype = proposal.get('proposal_type')
    if ptype not in PROPOSAL_TYPES:
        return {'ok': False, 'error': f'Unsupported proposal type: {ptype}'}

    journal_id = proposal.get('_journal_id')

    # --- Validate common requirements -------------------------------------
    if not journal_id:
        return {
            'ok': False,
            'error': ('This proposal lacks _journal_id — cannot locate the original session.'),
        }

    # --- Fetch source journal ---------------------------------------------
    try:
        src_journal = client.get_journal(journal_id)
    except Exception as api_err:
        return {'ok': False, 'error': f'Cannot fetch journal from Kanka: {api_err}'}

    if not src_journal:
        return {'ok': False, 'error': 'Source journal not found.'}

    # --- Compute 2x max_tokens for regeneration ---------------------------
    regen_max = REGEN_TOKEN_MULTIPLIER * config.active_max_tokens()

    # --- Dispatch by proposal type ----------------------------------------
    if ptype == PROPOSAL_TYPE_NEW_ENTITY:
        return _regenerate_new_entity(
            client,
            proposal,
            src_journal,
            regen_max,
            force=force,
        )
    else:
        return _regenerate_update(
            client,
            proposal,
            src_journal,
            regen_max,
            force=force,
            relation_tracker=relation_tracker,
        )


def regenerate_skipped_entity(client, *, journal_name=None, journal_id=None, entity_name=''):
    """Regenerate a proposal for an entity the LLM skipped during sync.

    Locates the source journal (by id, else by exact-name scan — no cursor
    filter, since the journal may predate the sync cursor), resolves the
    entity (mentioned-in-journal first, then a strict wiki-wide exact match),
    and re-runs :func:`build_synopsis_proposal` with ``force=True`` (the
    gentle reviewer-override note that makes the LLM propose even minor
    updates).

    Parameters
    ----------
    client : KankaClient
        Authenticated API client.
    journal_name : str | None
        Exact journal title (used when *journal_id* is absent or unresolvable).
    journal_id : int | str | None
        Journal id (preferred identifier when present).
    entity_name : str
        Entity name to regenerate (matched case-insensitively).

    Returns
    -------
    dict
        ``{'status': 'queued'|'skipped'|'error', 'error': str | None,
            'error_kind': 'upstream'|'not_found'|'llm'|None, 'journal': str,
            'entity': str, 'proposal': dict | None}``

        * ``upstream`` — Kanka could not be reached (callers map to 502).
        * ``not_found`` — journal or entity not found (callers map to 404).
        * ``llm`` — proposal generation failed (callers return ok=False).
        * ``skipped`` — the LLM saw no meaningful change; nothing to queue.
        * ``queued`` — proposal built in ``proposal``; the caller decides
          whether to persist it.

    State-free by design: the caller persists outcomes (entity-result log /
    proposal queue) — the same division of labour as :func:`regenerate_proposal`.
    """
    # Function-level imports: ingest_journal imports this module, so a
    # module-level import there would be circular.
    from kanka_wiki_updater.sync.ingest_journal import find_mentioned_entities
    from kanka_wiki_updater.sync.relation_types import RelationTypeTracker

    result = {
        'status': 'error',
        'error': None,
        'error_kind': None,
        'journal': journal_name or '',
        'entity': entity_name,
        'proposal': None,
    }

    # --- Locate the source journal (no cursor filter: the journal may
    #     predate the sync cursor) -----------------------------------------
    src_journal = None
    if journal_id not in (None, ''):
        try:
            src_journal = client.get_journal(int(journal_id))
        except Exception:
            src_journal = None
    if src_journal is None and journal_name:
        try:
            journals = client.get_journals(journal_types=config.SESSION_JOURNAL_TYPES or None)
        except Exception as exc:
            result['error'] = f'Cannot contact Kanka: {exc}'
            result['error_kind'] = 'upstream'
            return result
        for j in journals:
            if j.get('name') == journal_name:
                src_journal = j
                break
    if not src_journal:
        result['error'] = 'Journal not found'
        result['error_kind'] = 'not_found'
        return result
    jname = src_journal.get('name') or journal_name
    result['journal'] = jname

    # --- Resolve the entity by name (mentioned-in-journal first) ----------
    try:
        index = build_entity_index(client)
    except Exception as exc:
        result['error'] = f'Cannot build entity index: {exc}'
        result['error_kind'] = 'upstream'
        return result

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
        fallback_eid = exact_entity_match(entity_name, index)
        if fallback_eid is not None:
            target = (fallback_eid, index[fallback_eid])
    if target is None:
        result['error'] = f'Entity "{entity_name}" not found'
        result['error_kind'] = 'not_found'
        return result
    eid, ent = target

    # --- Regenerate with the gentle reviewer-override note -----------------
    tracker = RelationTypeTracker()
    tracker.load()
    prop = build_synopsis_proposal(eid, ent, src_journal, index, relation_tracker=tracker, force=True)

    if prop is None:
        result['status'] = 'skipped'
        return result
    if is_llm_error_stub(prop):
        result['error'] = prop['_llm_error']
        result['error_kind'] = 'llm'
        return result
    if not isinstance(prop, dict) or 'proposal_type' not in prop:
        result['error'] = 'Unexpected LLM output'
        result['error_kind'] = 'llm'
        return result

    result['status'] = 'queued'
    result['proposal'] = prop
    return result


def _regenerate_new_entity(client, proposal, src_journal, regen_max, force=False):
    """Regenerate a new-entity suggestion by re-running the LLM prompt."""
    entity_name = proposal.get('entity_name', '')
    if not entity_name:
        return {
            'ok': False,
            'error': 'This proposal lacks an entity name.',
        }

    # Strip HTML from the source journal for the prompt.
    session_text = strip_html(src_journal.get('entry', '') or '')
    if not session_text.strip():
        return {'ok': False, 'error': 'Source journal has no content.'}

    # Build known-names list (all entities currently in the wiki).
    known_names: list[str] = []
    for entity_list_key in ('characters', 'locations'):
        try:
            entities = getattr(client, f'get_{entity_list_key}')()
            known_names.extend(e.get('name', '') for e in entities if isinstance(e, dict))
        except Exception:
            pass

    user_prompt = NEW_ENTITY_USER_PROMPT_TEMPLATE.format(
        known_names='\n'.join(f'- {n}' for n in sorted(known_names)) or '(none yet)',
        journal_name=src_journal.get('name') or 'Session note',
        journal_date=src_journal.get('date') or src_journal.get('created_at', '') or '',
        session_text=session_text,
    )

    try:
        result = chat_json(NEW_ENTITY_SYSTEM_PROMPT, user_prompt, max_tokens=regen_max)
    except LLMError as e:
        return {'ok': False, 'error': f'LLM call failed: {e}'}
    except Exception as e:
        return {'ok': False, 'error': f'LLM call failed: {e}'}

    # Find the matching entity suggestion in LLM output.
    new_entities = result.get('new_entities', []) or []
    candidate = next(
        (ne for ne in new_entities if (ne.get('name') or '').strip().lower() == entity_name.lower()),
        None,
    )

    if not candidate:
        # LLM didn't suggest this entity — return the original draft.
        if force:
            return {
                'ok': True,
                'proposed_entry': proposal.get('draft_entry', ''),
                'change_summary': '(forced regeneration - LLM did not re-suggest this entity)',
                'uncertain': [],
                'truncated': False,
            }
        return {
            'ok': False,
            'error': 'LLM no longer suggests this entity.',
        }

    draft_entry = (candidate.get('draft_entry') or '').strip()
    if not draft_entry:
        if force:
            return {
                'ok': True,
                'proposed_entry': proposal.get('draft_entry', ''),
                'change_summary': '(forced regeneration - empty LLM output)',
                'uncertain': [],
                'truncated': False,
            }
        return {'ok': False, 'error': 'LLM returned an empty draft.'}

    is_truncated = looks_truncated(draft_entry)

    return {
        'ok': True,
        'proposed_entry': draft_entry,
        'change_summary': candidate.get('reason', ''),
        'uncertain': [],
        'truncated': is_truncated,
    }


def _regenerate_update(client, proposal, src_journal, regen_max, force=False, relation_tracker=None):
    """Regenerate an update proposal by fetching fresh entity data and re-running the LLM."""
    entity_id = proposal.get('entity_id')
    local_id = proposal.get('entity_local_id')

    if not entity_id:
        return {
            'ok': False,
            'error': ('This proposal lacks the data needed to regenerate. Re-run the sync for fresh proposals.'),
        }

    # --- Fetch fresh entity data (may have changed since original sync) ----
    try:
        entity_raw = client.fetch_by_kind(proposal['entity_kind'])
    except Exception as api_err:
        return {'ok': False, 'error': f'Cannot contact Kanka to fetch entities: {api_err}'}

    # Find current entity by local_id (internal DB ID)
    entity_data = next(
        (to_dict(e) for e in entity_raw if to_dict(e).get('id') == local_id),
        None,
    )
    if not entity_data:
        return {'ok': False, 'error': 'Entity not found.'}

    # --- Build entity dict expected by build_synopsis_proposal -------------
    entity = {
        'name': proposal['entity_name'],
        'kind': proposal['entity_kind'],
        'entry': entity_data.get('entry') or '',
        'local_id': local_id,
        'entity_id': entity_data.get('entity_id'),
    }

    # --- Build entity index for relation resolution ------------------------
    idx = build_entity_index(client)

    # --- Call the synopsis generator --------------------------------------
    result_proposal = build_synopsis_proposal(
        int(entity_id),
        entity,
        src_journal,
        idx,
        max_tokens=regen_max,
        relation_tracker=relation_tracker,
    )

    # LLM connection/call error — surface the real message
    if is_llm_error_stub(result_proposal):
        return {'ok': False, 'error': f'LLM call failed: {result_proposal["_llm_error"]}'}

    # No meaningful change — either error or force through
    if result_proposal is None:
        if not force:
            return {
                'ok': False,
                'error': 'LLM returned no meaningful change (identical to current).',
            }
        # Forced regeneration with identical output: build minimal proposal
        return {
            'ok': True,
            'proposed_entry': proposal.get('proposed_entry', entity_data.get('entry') or ''),
            'change_summary': '(forced regeneration - no meaningful change)',
            'uncertain': [],
            'truncated': False,
        }

    # --- Return success dict -----------------------------------------------
    return {
        'ok': True,
        'proposed_entry': result_proposal['proposed_entry'],
        'change_summary': result_proposal.get('change_summary', ''),
        'relation_changes': result_proposal.get('relation_changes', []),
        'uncertain': result_proposal.get('uncertain', []),
        'truncated': False,  # regeneration resets truncated flag
    }
