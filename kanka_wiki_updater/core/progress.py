"""In-memory progress tracker for sync_pipeline journal processing.

Uses \\r carriage return to overwrite the same terminal line so the user
always sees current progress without spammy output (disabled on Windows
where PowerShell/cmd do not reliably handle \\r).
"""

import os
import sys


class ProgressTracker:
    """Track per-journal work units with an in-place Unicode progress bar."""

    def __init__(self, total: int, stream=None) -> None:
        self.total = max(total, 1)  # avoid division by zero if total is 0
        self.done = 0
        self._max_width = 0
        # Render target; defaults to stdout, injectable for tests.
        self._stream = stream if stream is not None else sys.stdout
        self._unicode = self._check_unicode(self._stream)
        # Disable in-place updates on Windows — PowerShell and cmd do not
        # reliably process \\r (carriage return), causing garbled output.
        self._use_cr = os.name != 'nt'

    @classmethod
    def _check_unicode(cls, stream=None):
        # Injected streams (e.g. StringIO) may lack .encoding -- assume utf-8.
        encoding = getattr(stream or sys.stdout, 'encoding', None) or 'utf-8'
        try:
            '█'.encode(encoding)
            return True
        except (UnicodeEncodeError, LookupError):
            return False

    @property
    def filled(self):
        return '█' if self._unicode else '='

    @property
    def empty(self):
        return '░' if self._unicode else '-'

    def _render(self, label: str = '') -> str:
        """Return a progress bar string like '[████░░ 60%] [LLM for Alice...]'.

        Uses full block chars (█) for done portion and empty blocks (░) for remaining.
        Falls back to ASCII ('=' / '-') on terminals that don't support Unicode.
        Percentage rounds up to avoid showing 100% until the final mark_done().
        """
        pct = min(int((self.done / self.total) * 100), 100)
        filled_count = min(int(self.done / self.total * 20), 20)
        empty_count = 20 - filled_count

        bar = self.filled * filled_count + self.empty * empty_count
        header = f'[{bar} {pct}%]'
        if label:
            header += f' {label}'
        return header

    def mark_done(self, label: str = '') -> None:
        """Increment done count and render the bar."""
        self.done += 1
        rendered = self._render(label)
        width = len(rendered)
        if width > self._max_width:
            self._max_width = width
        if self._use_cr:
            self._stream.write(f'\r{rendered}{" " * (self._max_width - width)}')
        else:
            print(rendered, file=self._stream)
        self._stream.flush()

    def finish(self) -> None:
        """Final render with newline so cursor is clean for next journal or prompt."""
        rendered = self._render('')
        width = len(rendered)
        if self._use_cr:
            self._stream.write(f'\r{rendered}{" " * (self._max_width - width)}\n')
        else:
            print(rendered, file=self._stream)
        self._stream.flush()
