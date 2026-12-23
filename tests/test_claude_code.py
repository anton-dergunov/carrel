"""Which Claude Code carrel runs (claude_code.py)."""

import pytest

from carrel import claude_code
from carrel.claude_code import BUNDLED, ClaudeCode, parts


def program(path, version):
    """A `claude` that says its version, and counts how often it is asked."""
    path.write_text(f"#!/bin/sh\necho run >> '{path}.runs'\necho '{version} (Claude Code)'\n")
    path.chmod(0o755)
    return path


def runs(path):
    return len((path.parent / f"{path.name}.runs").read_text().splitlines())


@pytest.fixture
def install(tmp_path, monkeypatch):
    def put(version):
        path = program(tmp_path / "claude", version)
        monkeypatch.setattr(claude_code, "installed", lambda: path)
        return path

    return put


def test_versions_compare_as_numbers():
    assert parts("2.1.357 (Claude Code)") == (2, 1, 357)
    assert parts("2.1.1000") > parts("2.1.357") > parts("2.1.99") > parts("not a version")


def test_the_installed_one_when_it_is_newer(install):
    path = install("999.0.1")
    claude = ClaudeCode()
    assert claude.find() == claude.find() == (str(path), "999.0.1")
    assert runs(path) == 1


def test_the_bundled_one_otherwise(install, monkeypatch):
    install("1.0.0")
    assert ClaudeCode().find() == (None, BUNDLED)
    install(BUNDLED)
    assert ClaudeCode().find() == (None, BUNDLED)
    install("broken")
    assert ClaudeCode().find() == (None, BUNDLED)
    monkeypatch.setattr(claude_code, "installed", lambda: None)
    assert ClaudeCode().find() == (None, BUNDLED)


def test_an_update_is_seen_without_a_restart(tmp_path, monkeypatch):
    """The installer keeps a link to the release it last installed."""
    link = tmp_path / "claude"
    link.symlink_to(program(tmp_path / "old", "999.0.1"))
    monkeypatch.setattr(claude_code, "installed", lambda: link)
    claude = ClaudeCode()
    assert claude.find()[1] == "999.0.1"
    link.unlink()
    link.symlink_to(program(tmp_path / "new", "999.0.2"))
    assert claude.find() == (str(link), "999.0.2")


def test_one_chosen_for_good(install, tmp_path):
    install("999.0.1")
    assert ClaudeCode("bundled").find() == (None, BUNDLED)
    older = program(tmp_path / "older", "1.2.3")
    assert ClaudeCode(str(older)).find() == (str(older), "1.2.3")
    assert ClaudeCode(str(tmp_path / "none")).find()[1] == ""
