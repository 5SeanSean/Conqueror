"""The dashboard reaps orphaned dispatchers safely — clears dead/garbage locks,
never touches its own, and (verified elsewhere) only kills real dispatchers."""
import os

import dashboard.app as app


def _iso(monkeypatch, tmp_path, name=".dispatcher.pid"):
    lock = tmp_path / name
    monkeypatch.setattr(app, "DISPATCHER_PID_LOCK", lock)
    monkeypatch.setattr(app.bus, "publish", lambda e: None)
    return lock


def test_reap_clears_dead_pid(monkeypatch, tmp_path):
    lock = _iso(monkeypatch, tmp_path)
    lock.write_text("999999")               # not a live process
    assert app._reap_stale_dispatcher() is None
    assert not lock.exists()                # stale lock cleared


def test_reap_clears_garbage(monkeypatch, tmp_path):
    lock = _iso(monkeypatch, tmp_path)
    lock.write_text("not-a-pid")
    assert app._reap_stale_dispatcher() is None
    assert not lock.exists()


def test_reap_ignores_own_pid(monkeypatch, tmp_path):
    lock = _iso(monkeypatch, tmp_path)
    lock.write_text(str(os.getpid()))       # the dashboard itself
    assert app._reap_stale_dispatcher() is None
    assert lock.exists()                    # our own lock left intact


def test_reap_no_file(monkeypatch, tmp_path):
    _iso(monkeypatch, tmp_path, name="absent.pid")
    assert app._reap_stale_dispatcher() is None
