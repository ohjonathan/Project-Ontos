from __future__ import annotations

from ontos.core import git as git_core


def test_workspace_clean_fails_closed_when_git_is_unavailable(tmp_path, monkeypatch) -> None:
    def missing(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(git_core.subprocess, "run", missing)
    clean, reason = git_core.is_workspace_clean(tmp_path)
    assert clean is False
    assert "not found" in (reason or "")
