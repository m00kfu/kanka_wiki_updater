"""Small text-processing helpers shared across the pipeline."""

_TRUNCATION_PUNCTUATION = (',', ':', ';', '(', '[')


def looks_truncated(text: str) -> bool:
    """True when *text* ends in punctuation that suggests a cut-off draft.

    Shared truncation heuristic for proposal drafts (new-entity scan and
    regeneration). Note the ``len(text) > 1`` guard: single-character
    drafts are never flagged (preserved verbatim from the two original
    inline copies).

    ``llm.providers._looks_truncated`` is a related but distinct helper
    (dict-based, superset of rules) and intentionally not merged here.
    """
    if not text:
        return False
    last = text.rstrip()[-1:] if len(text) > 1 else ''
    return last in _TRUNCATION_PUNCTUATION
