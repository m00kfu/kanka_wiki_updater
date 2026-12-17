#!/usr/bin/env python3
"""Web-based review UI for Kanka Wiki Updater.

Launch with: python -m kanka_wiki_updater.review.web

Serves a single-page web app at http://127.0.0.1:5555 that reads and writes
the state database — the same data used by review.py. Both can coexist
without conflict; they just need to agree on the proposal schema.

Routes live in sibling blueprint modules (``routes_review``, ``routes_sync``,
``routes_revert``, ``routes_meta``); shared infrastructure lives in ``deps``,
``entity_index``, ``sse``, ``sync_jobs``, and ``revert_conflicts``.  This
module is the thin app factory plus the compat re-exports the test suite
asserts against (SSE schema contract + ``create_app``).
"""

import os

from flask import Flask

from kanka_wiki_updater.core import db as _db
from kanka_wiki_updater.review.web.routes_meta import bp as meta_bp
from kanka_wiki_updater.review.web.routes_revert import bp as revert_bp
from kanka_wiki_updater.review.web.routes_review import bp as review_bp
from kanka_wiki_updater.review.web.routes_sync import bp as sync_bp
from kanka_wiki_updater.review.web.sse import _SSECallbackEmitter as _SSECallbackEmitter
from kanka_wiki_updater.sync.sync_events import ENTITY_STATUSES as ENTITY_STATUSES
from kanka_wiki_updater.sync.sync_events import EVENT_ENTITY_PROGRESS as EVENT_ENTITY_PROGRESS
from kanka_wiki_updater.sync.sync_events import EVENT_PROPOSAL_PUSHED as EVENT_PROPOSAL_PUSHED
from kanka_wiki_updater.sync.sync_events import EVENT_STATUS_CHANGE as EVENT_STATUS_CHANGE
from kanka_wiki_updater.sync.sync_events import EVENT_SYNC_COMPLETE as EVENT_SYNC_COMPLETE
from kanka_wiki_updater.sync.sync_events import EVENT_SYNC_PHASE as EVENT_SYNC_PHASE
from kanka_wiki_updater.sync.sync_events import EVENT_SYNC_START as EVENT_SYNC_START


def create_app():
    """Create and configure the Flask application."""
    _db.init_db()  # ensure tables exist before any route runs
    _here = os.path.dirname(os.path.abspath(__file__))
    app = Flask(__name__, template_folder='templates', static_folder=os.path.join(_here, 'static'))
    app.register_blueprint(review_bp)
    app.register_blueprint(sync_bp)
    app.register_blueprint(revert_bp)
    app.register_blueprint(meta_bp)
    return app


def main():
    """Entry point for `python -m kanka_wiki_updater.review_web`."""
    app = create_app()
    print('Starting Kanka Wiki Review UI...')
    print('Open http://127.0.0.1:5555 in your browser')
    app.run(host='127.0.0.1', port=5555, debug=False)


if __name__ == '__main__':
    main()
