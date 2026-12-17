"""
Thin re-export of LLM provider functionality.

All provider and HTTP call logic lives in ``llm/providers.py``; this module
exists for backward compatibility so existing callers can keep importing
from ``llm.client``.
"""

from .providers import (
    LLMError,
    chat_json,
)

__all__ = ['LLMError', 'chat_json']
