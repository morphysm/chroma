"""Naming other colour programs (SDD §5). Read-only; never stops anything."""

from __future__ import annotations

import subprocess

from chroma import coexistence as co


def fake_proc(tmp_path, comms):
    root = tmp_path / "proc"
    for pid, comm in enumerate(comms, start=100):
        (root / str(pid)).mkdir(parents=True)
        (root / str(pid) / "comm").write_text(comm + "\n")
    (root / "self").mkdir()  # non-numeric entries are skipped
    (root / "999").mkdir()  # a process that vanished (no comm file)
    return root


def test_running_tools_found_by_name(tmp_path):
    root = fake_proc(tmp_path, ["bash", "redshift-gtk", "redshift", "gammastep-indic", "xflux", "Xorg"])
    assert co.running_tools(root) == ["Gammastep", "Redshift", "f.lux"]


def test_nothing_running(tmp_path):
    assert co.running_tools(fake_proc(tmp_path, ["bash", "cinnamon"])) == []
    assert co.start_warning(fake_proc(tmp_path / "b", ["bash"])) == ""
    assert co.running_tools(tmp_path / "missing") == []


def test_start_warning_names_the_program_and_promises_not_to_stop_it(tmp_path):
    w = co.start_warning(fake_proc(tmp_path, ["redshift"]))
    assert w.startswith("Redshift is running.") and "will not stop it" in w


def test_night_light_read_with_gsettings_only():
    calls = []

    def run(args):
        calls.append(args)
        if args[1].startswith("org.cinnamon"):
            raise subprocess.CalledProcessError(1, args)  # schema not installed
        return "true"

    assert co.night_light_on(run) is True
    assert all(a[0] == "get" and a[2] == "night-light-enabled" for a in calls)  # reads only


def test_night_light_off_or_gsettings_missing():
    assert co.night_light_on(lambda a: "false") is False

    def missing(a):
        raise FileNotFoundError("gsettings")

    assert co.night_light_on(missing) is False

    def slow(a):
        raise subprocess.TimeoutExpired(a, 1.5)

    assert co.night_light_on(slow) is False


def test_likely_causes(tmp_path):
    causes = co.likely_causes(fake_proc(tmp_path, ["gammastep"]), run=lambda a: "true")
    assert causes == ["Gammastep is running", "Night Light is turned on in your display settings"]
