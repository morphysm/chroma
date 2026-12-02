"""The eye on the desktop: once, only if there is a desktop folder, never put back."""

from __future__ import annotations

import os
import stat

import pytest

from chroma import desktop_icon


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    (h / "Desktop").mkdir(parents=True)
    return h


@pytest.fixture
def entry(tmp_path):
    e = tmp_path / "chroma.desktop"
    e.write_text("[Desktop Entry]\nName=CHROMA\nExec=/opt/chroma/chroma --backend x11\n")
    return e


def run(home, entry, env, trusted=None):
    return desktop_icon.ensure(entry=entry, home=home, environ=env,
                               trust=(trusted.append if trusted is not None else lambda p: None))


def test_first_start_puts_an_executable_copy_on_the_desktop(home, entry, tmp_path):
    env = {"XDG_CONFIG_HOME": str(tmp_path / "config")}
    trusted = []
    assert run(home, entry, env, trusted) == "created"
    icon = home / "Desktop" / "chroma.desktop"
    assert icon.read_text() == entry.read_text()
    assert stat.S_IMODE(icon.stat().st_mode) == 0o755
    assert trusted == [icon]


def test_deleted_icon_is_not_put_back(home, entry, tmp_path):
    env = {"XDG_CONFIG_HOME": str(tmp_path / "config")}
    assert run(home, entry, env) == "created"
    (home / "Desktop" / "chroma.desktop").unlink()
    assert run(home, entry, env) == "done-before"
    assert not (home / "Desktop" / "chroma.desktop").exists()


def test_an_existing_icon_is_left_alone(home, entry, tmp_path):
    env = {"XDG_CONFIG_HOME": str(tmp_path / "config")}
    own = home / "Desktop" / "chroma.desktop"
    own.write_text("mine")
    assert run(home, entry, env) == "exists"
    assert own.read_text() == "mine"


def test_translated_desktop_folder(home, entry, tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    (home / "Área de Trabalho").mkdir()
    (config / "user-dirs.dirs").write_text('XDG_DESKTOP_DIR="$HOME/Área de Trabalho"\n')
    assert run(home, entry, {"XDG_CONFIG_HOME": str(config)}) == "created"
    assert (home / "Área de Trabalho" / "chroma.desktop").exists()


@pytest.mark.parametrize("line", ['XDG_DESKTOP_DIR="$HOME/"', 'XDG_DESKTOP_DIR="$HOME/Missing"'])
def test_no_desktop_folder_means_no_icon_and_no_marker(home, entry, tmp_path, line):
    config = tmp_path / "config"
    config.mkdir()
    (config / "user-dirs.dirs").write_text(line + "\n")
    env = {"XDG_CONFIG_HOME": str(config)}
    assert run(home, entry, env) == "no-desktop"
    assert not (config / "chroma" / desktop_icon.MARKER).exists()
    assert os.listdir(home / "Desktop") == []


def test_not_installed_means_nothing_happens(home, tmp_path):
    env = {"XDG_CONFIG_HOME": str(tmp_path / "config")}
    assert run(home, tmp_path / "missing.desktop", env) == "no-entry"
    assert os.listdir(home / "Desktop") == []


def test_a_trust_failure_does_not_matter(home, entry, tmp_path):
    def broken(_):
        raise OSError("no gio")

    env = {"XDG_CONFIG_HOME": str(tmp_path / "config")}
    assert desktop_icon.ensure(entry=entry, home=home, environ=env, trust=broken) == "created"


def test_from_source_the_desktop_is_never_touched(monkeypatch, journal_dir):
    import sys

    from chroma import cli

    monkeypatch.delattr(sys, "frozen", raising=False)
    called = []
    monkeypatch.setattr(desktop_icon, "ensure", lambda **k: called.append(1))
    monkeypatch.setattr("chroma.app.run_gui", lambda *a, **k: 0)
    assert cli.main(["--journal-dir", str(journal_dir)]) == 0
    assert called == []
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert cli.main(["--journal-dir", str(journal_dir), "--backend", "mock"]) == 0
    assert called == [1]
