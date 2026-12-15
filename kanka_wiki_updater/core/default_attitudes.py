"""Default starting attitudes for new relations (guideline for LLM prompts).

``DEFAULT_ATTITUDES`` is derived from :mod:`core.relation_vocabulary` (the
single source of truth for relation-label metadata) — entries whose
``default_attitude`` is set. Keys are canonical lowercase labels (e.g.
``'member of'``).

:func:`attitude_guidance_text` formats the table for inclusion in the LLM
system prompt so it can choose an informed starting attitude when creating
brand-new relations with no prior score in Kanka.
"""

from __future__ import annotations

from kanka_wiki_updater.core.relation_vocabulary import DEFAULT_ATTITUDES


def attitude_guidance_text() -> str:
    """Return a formatted block for inclusion in LLM prompts.

    Groups relation types by their suggested starting attitude value and
    presents them compactly so the LLM can quickly find the right baseline.
    """
    lines = [
        'For **new relations** (action: create) with no prior attitude, use these suggested '
        'starting points as your baseline before applying any shift:'
    ]

    # Group by attitude value for compactness
    groups: dict[int, list[str]] = {}
    for key, val in DEFAULT_ATTITUDES.items():
        label = key.replace('_', ' ')
        groups.setdefault(val, []).append(label)

    for val in sorted(groups):
        labels = ', '.join(sorted(groups[val]))
        sign = '+' if val > 0 else ''
        lines.append(f'  {sign}{val}: {labels}')

    return '\n'.join(lines) + ('\n\nThen output `attitude_delta` relative to that baseline.')
