"""Tests for core.debug.make_debug — the consolidated KANKA_DEBUG helper."""

from kanka_wiki_updater.core import debug as debug_module


def test_make_debug_prints_tagged_line_when_enabled(monkeypatch, capsys):
    monkeypatch.setenv('KANKA_DEBUG', '1')
    _debug = debug_module.make_debug('TEST')
    _debug('hello', 42)
    assert capsys.readouterr().err == '[TEST] hello 42\n'


def test_make_debug_is_noop_when_flag_unset(monkeypatch, capsys):
    monkeypatch.delenv('KANKA_DEBUG', raising=False)
    _debug = debug_module.make_debug('TEST')
    _debug('invisible')
    assert capsys.readouterr().err == ''


def test_flag_captured_at_factory_time(monkeypatch, capsys):
    # Matches the previous per-module pattern: the flag is read when the
    # factory is called (module import time), not on every call.
    monkeypatch.delenv('KANKA_DEBUG', raising=False)
    _debug = debug_module.make_debug('TEST')
    monkeypatch.setenv('KANKA_DEBUG', '1')
    _debug('still quiet')
    assert capsys.readouterr().err == ''


def test_every_former_debug_site_binds_the_shared_factory():
    # The modules that hand-rolled _debug must now bind the factory,
    # so no module-private copy can drift again.  The review.web site moved
    # to sibling modules in the R-N4 split.
    from kanka_wiki_updater.core import entity_match, kanka_client
    from kanka_wiki_updater.review.web import entity_index, routes_review
    from kanka_wiki_updater.sync import ingest_journal, sync_engine

    for module in (entity_match, kanka_client, ingest_journal, sync_engine, entity_index, routes_review):
        assert callable(module._debug)
        assert not hasattr(module, '_DEBUG')
