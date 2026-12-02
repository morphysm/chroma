"""Minimal UI on the offscreen Qt platform (A01, A15, A17 basics).

The window talks to a real watchdog process over the mock backend, exactly as the
application does.
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from chroma.app import build  # noqa: E402
from chroma.presets import get_preset  # noqa: E402
from chroma.ramps import compute_ramp  # noqa: E402

pytestmark = pytest.mark.gui


def ramps(mock):
    return {c: mock.current_ramp(c) for c in (63, 64)}


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def ui(qapp, spec, journal_dir):
    client, controller, window = build(spec, journal_dir)
    window.show()
    controller.start()
    qapp.processEvents()
    yield controller, window
    controller.shutdown()
    window.close()


def test_a01_window_starts_neutral_on_mock(ui, mock, baseline):
    controller, w = ui
    assert w.preset_box.currentIndex() == 0
    assert "mock" in w.backend_label.text() and "nothing on your screen" in w.backend_label.text()
    assert "MOCK-DP-1 + MOCK-HDMI-1 (mirrored)" in w.units_label.text()
    assert w.preset_box.isEnabled() and w.strength.value() == 35
    assert mock.write_count() == 0 and ramps(mock) == baseline


def test_select_palette_and_reset_shortcut(ui, qapp, mock, baseline):
    controller, w = ui
    idx = w.preset_box.findData("amber")
    w.preset_box.setCurrentIndex(idx)
    w.preset_box.activated.emit(idx)
    qapp.processEvents()
    st = get_preset("amber").settings(0.35)
    assert ramps(mock) == {c: compute_ramp(baseline[c], st) for c in baseline}
    QTest.keyClick(w, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier)
    qapp.processEvents()
    assert ramps(mock) == baseline
    assert w.preset_box.currentIndex() == 0


def test_strength_slider_debounced_apply(ui, qapp, mock, baseline):
    controller, w = ui
    w.preset_box.activated.emit(w.preset_box.findData("deep_red"))
    w.strength.setValue(70)
    w._commit_strength()
    qapp.processEvents()
    assert controller.strength == 0.70
    assert mock.current_ramp(63) == compute_ramp(baseline[63], get_preset("deep_red").settings(0.70))


def test_reset_cancels_pending_slider_commit(ui, qapp, mock, baseline):
    controller, w = ui
    w.preset_box.activated.emit(w.preset_box.findData("amber"))
    w.strength.setValue(90)  # starts debounce timer
    w.reset_btn.click()
    QTest.qWait(200)  # longer than the debounce interval
    assert ramps(mock) == baseline


def test_a15_monochrome_item_disabled(ui):
    _, w = ui
    idx = w.preset_box.findData("monochrome")
    item = w.preset_box.model().item(idx)
    assert not item.isEnabled()
    assert "unavailable" in w.preset_box.itemText(idx)


def test_a17_keyboard_and_accessible_names(ui):
    _, w = ui
    for widget in (w.preset_box, w.strength, w.reset_btn):
        assert widget.focusPolicy() & Qt.FocusPolicy.TabFocus
        assert widget.accessibleName()
    assert w.reset_shortcut.key().toString() == "Ctrl+R"
    w.preset_box.setFocus()
    assert w.preset_box.nextInFocusChain() is not None


def test_close_restores(qapp, spec, journal_dir, mock, baseline):
    client, controller, w = build(spec, journal_dir)
    w.show()
    controller.start()
    controller.select_preset("violet")
    assert ramps(mock) != baseline
    controller.shutdown()  # what aboutToQuit does on window close
    w.close()
    assert ramps(mock) == baseline
    assert client.proc.returncode == 0


GUI_SIGNAL_SCRIPT = r"""
import sys
from pathlib import Path
from PySide6.QtWidgets import QApplication
from chroma.app import build, _install_unix_signal_bridge
from chroma.backends import BackendSpec
app = QApplication([])
_install_unix_signal_bridge(app)
client, ctl, w = build(BackendSpec("mock", sys.argv[1]), Path(sys.argv[2]))
app.aboutToQuit.connect(ctl.shutdown)
w.show()
ctl.start()
assert ctl.select_preset("amber")
print(client.pid, flush=True)
sys.exit(app.exec())
"""


@pytest.mark.parametrize("sig", ["SIGTERM", "SIGINT"])
def test_gui_process_signal_quits_and_restores(mock_path, mock, baseline, journal_dir, sig):
    import signal
    import subprocess
    import sys

    from chroma.recovery import JournalStore, OwnerLock

    gui = subprocess.Popen([sys.executable, "-c", GUI_SIGNAL_SCRIPT, str(mock_path), str(journal_dir)],
                           stdout=subprocess.PIPE, text=True)
    try:
        int(gui.stdout.readline())
        assert ramps(mock) != baseline
        gui.send_signal(getattr(signal, sig))
        assert gui.wait(timeout=15) == 0
        assert ramps(mock) == baseline
        assert not JournalStore(journal_dir).exists()
        assert OwnerLock(journal_dir).live_owner_pid() is None
    finally:
        if gui.poll() is None:
            gui.kill()
