"""Shared KANKA_DEBUG-gated debug printing.

Debug output used to be hand-rolled per module (five copies of the same
``_DEBUG = bool(os.environ.get('KANKA_DEBUG'))`` + ``_debug`` pair, each with
its own tag). This module is the single home: every module binds a
module-local ``_debug`` from :func:`make_debug` so the flag handling and the
``[tag] ...`` output format live in one place.

Set ``KANKA_DEBUG`` in the environment to enable; when unset the returned
callable is a no-op.
"""

import os
import sys


def make_debug(tag: str):
    """Return a ``_debug(*args)`` callable that prints ``[tag] ...`` to stderr.

    The flag is captured when the factory is called (i.e. at module import
    time), matching the previous per-module ``_DEBUG`` pattern — changing the
    environment variable after import has no effect.
    """
    enabled = bool(os.environ.get('KANKA_DEBUG'))

    def _debug(*args):
        if enabled:
            print(f'[{tag}]', *args, file=sys.stderr)

    return _debug
