"""
Thin re-export of LLM provider functionality.

All provider and HTTP call logic lives in ``llm/providers.py``; this module
exists for backward compatibility so existing callers can keep importing
from ``llm.client``.
"""

from .providers import (
    JSON_BLOCK_RE,
    LLMError,
    chat_json,
)

__all__ = ['JSON_BLOCK_RE', 'LLMError', 'chat_json']
