import os

from common import fsutil
from common.fsutil import atomic_write_text, replace_with_retry


def test_retries_while_windows_holds_the_file(tmp_path, monkeypatch):
    real = os.replace
    calls = {"n": 0}

    def locked_twice(src, dst):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError(5, "Access is denied")
        real(src, dst)

    monkeypatch.setattr(fsutil.os, "replace", locked_twice)
    target = tmp_path / "gateway.json"
    target.write_text("old")
    assert atomic_write_text(target, "new")
    assert target.read_text() == "new" and calls["n"] == 3
    assert not list(tmp_path.glob(".tmp-*"))


def test_falls_back_to_in_place_write_if_always_locked(tmp_path, monkeypatch):
    def always_locked(src, dst):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(fsutil.os, "replace", always_locked)
    tmp = tmp_path / ".tmp-x"
    tmp.write_text("new")
    target = tmp_path / "gateway.json"
    target.write_text("old")
    replace_with_retry(tmp, target, sleep=lambda s: None)
    assert target.read_text() == "new" and not tmp.exists()


def test_unchanged_content_is_not_rewritten(tmp_path, monkeypatch):
    target = tmp_path / "a.json"
    assert atomic_write_text(target, "{}")
    monkeypatch.setattr(fsutil.os, "replace", lambda *a: (_ for _ in ()).throw(AssertionError))
    assert atomic_write_text(target, "{}") is False


def test_written_files_are_world_readable(tmp_path):
    target = tmp_path / "t.json"
    atomic_write_text(target, "[]")
    if os.name != "nt":
        assert oct(target.stat().st_mode & 0o777) == "0o644"
