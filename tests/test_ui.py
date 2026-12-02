"""Main window on the offscreen Qt platform (A01, A10, A15, A17, fades).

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
from chroma.presets import BUILTIN_PRESETS, get_preset  # noqa: E402
from chroma.ramps import FilterSettings, compute_ramp  # noqa: E402
from chroma.ui import theme  # noqa: E402

pytestmark = pytest.mark.gui


def ramps(mock):
    return {c: mock.current_ramp(c) for c in (63, 64)}


def expected(baseline, settings):
    return {c: compute_ramp(baseline[c], settings) for c in baseline}


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _open(qapp, spec, journal_dir, transition_seconds):
    client, controller, window = build(spec, journal_dir, transition_seconds=transition_seconds)
    window.show()
    controller.start()
    qapp.processEvents()
    return client, controller, window


@pytest.fixture
def ui(qapp, spec, journal_dir):
    """Window without fades, so each action's result is checked synchronously."""
    client, controller, window = _open(qapp, spec, journal_dir, 0)
    yield controller, window
    controller.shutdown()
    window.close()


@pytest.fixture
def ui_fading(qapp, spec, journal_dir):
    client, controller, window = _open(qapp, spec, journal_dir, 0.3)
    yield controller, window
    controller.shutdown()
    window.close()


def test_a01_window_starts_neutral_on_mock(ui, mock, baseline):
    controller, w = ui
    assert not any(c.button.isChecked() for c in w.cards.values())
    assert "none" in w.active_label.text()
    assert "mock" in w.backend_label.text() and "nothing on your screen" in w.backend_label.text()
    assert "MOCK-DP-1 + MOCK-HDMI-1 (mirrored)" in w.units_label.text()
    assert w.strength.value() == 35 and w.dimming.value() == 100
    assert mock.write_count() == 0 and ramps(mock) == baseline


def test_grid_is_two_by_four_with_text_labels(ui):
    _, w = ui
    assert len(w.cards) == 8
    assert sorted(w._positions.values()) == [(r, c) for r in range(2) for c in range(4)]
    for p in BUILTIN_PRESETS:
        card = w.cards[p.key]
        assert card.name_label.text() == p.name
        assert card.category_label.text() == p.category


def test_click_card_applies_and_marks_selection_with_text(ui, qapp, mock, baseline):
    controller, w = ui
    w.cards["amber"].button.click()
    qapp.processEvents()
    assert ramps(mock) == expected(baseline, get_preset("amber").settings(0.35))
    card = w.cards["amber"]
    assert card.button.isChecked() and "Active" in card.state_label.text()
    assert "Amber" in w.active_label.text()
    assert sum(c.button.isChecked() for c in w.cards.values()) == 1
    QTest.keyClick(w, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier)
    qapp.processEvents()
    assert ramps(mock) == baseline
    assert not card.button.isChecked() and card.state_label.text() == ""


def test_a10_information_never_applies_a_filter(ui, qapp, mock, baseline):
    controller, w = ui
    for p in BUILTIN_PRESETS:
        w.cards[p.key].info_btn.click()
        qapp.processEvents()
        assert w.info_panel.isVisible() and w.info_panel.key == p.key
        assert p.name in w.info_panel.title.text()
    assert mock.write_count() == 0 and ramps(mock) == baseline
    assert controller.view().preset_key is None
    # with a palette active, reading about another one changes nothing either
    w.cards["amber"].button.click()
    qapp.processEvents()
    n, amber = mock.write_count(), ramps(mock)
    w.cards["violet"].info_btn.click()
    w.info_panel.close_btn.click()
    qapp.processEvents()
    assert mock.write_count() == n and ramps(mock) == amber
    assert controller.view().preset_key == "amber"
    assert not w.info_panel.isVisible()


def test_info_panel_toggles_and_shows_one_palette_at_a_time(ui, qapp):
    _, w = ui
    w.cards["amber"].info_btn.click()
    w.cards["deep_red"].info_btn.click()
    qapp.processEvents()
    assert w.info_panel.key == "deep_red"
    assert not w.cards["amber"].info_btn.isChecked()
    assert "night vision" in w.info_panel.why.text()
    assert w.info_panel.what_heading.text() == "What it does" and w.info_panel.tip.isVisibleTo(w)
    w.cards["deep_red"].info_btn.click()  # second press closes it
    qapp.processEvents()
    assert not w.info_panel.isVisible()


def test_a15_monochrome_card_unavailable_but_explained(ui, qapp, mock):
    _, w = ui
    card = w.cards["monochrome"]
    assert not card.button.isEnabled()
    assert card.state_label.text() == "Unavailable"
    assert card.info_btn.isEnabled()
    card.info_btn.click()
    qapp.processEvents()
    assert "will not fake it with dimming" in w.info_panel.availability.text()
    assert w.info_panel.availability.isVisible()
    assert w.info_panel.what_heading.text() == "What it would do"
    assert not w.info_panel.tip.isVisibleTo(w)
    assert mock.write_count() == 0


def test_dimming_slider_without_palette(ui, qapp, mock, baseline):
    controller, w = ui
    w.dimming.setValue(80)
    w._commit_dimming()
    qapp.processEvents()
    assert controller.dimming == 0.8 and w.dimming_value.text() == "80%"
    assert ramps(mock) == expected(baseline, FilterSettings((1.0, 1.0, 1.0), 0.0, 0.8))
    w.reset_btn.click()
    qapp.processEvents()
    assert ramps(mock) == baseline and w.dimming.value() == 100


def test_dimming_slider_range_never_below_half(ui):
    _, w = ui
    assert (w.dimming.minimum(), w.dimming.maximum()) == (50, 100)


def test_strength_slider_debounced_apply(ui, qapp, mock, baseline):
    controller, w = ui
    w.cards["deep_red"].button.click()
    w.strength.setValue(70)
    w._commit_strength()
    qapp.processEvents()
    assert controller.strength == 0.70
    assert mock.current_ramp(63) == compute_ramp(baseline[63], get_preset("deep_red").settings(0.70))


def test_reset_cancels_pending_slider_commits(ui, qapp, mock, baseline):
    controller, w = ui
    w.cards["amber"].button.click()
    w.strength.setValue(90)  # starts debounce timers
    w.dimming.setValue(60)
    w.reset_btn.click()
    QTest.qWait(250)  # longer than the debounce interval
    assert ramps(mock) == baseline


def test_fade_on_screen_then_exact_target(ui_fading, qapp, mock, baseline):
    controller, w = ui_fading
    w.cards["amber"].button.click()
    assert controller.view().animating
    QTest.qWait(700)
    assert not controller.view().animating
    assert ramps(mock) == expected(baseline, get_preset("amber").settings(0.35))
    assert mock.write_count() <= 2 * 25  # bounded number of frames


def test_reset_during_fade_is_immediate(ui_fading, qapp, mock, baseline):
    controller, w = ui_fading
    w.cards["deep_red"].button.click()
    QTest.qWait(100)
    w.reset_btn.click()
    assert ramps(mock) == baseline  # no event-loop turn needed
    n = mock.write_count()
    QTest.qWait(500)
    assert ramps(mock) == baseline and mock.write_count() == n


def test_a17_keyboard_and_accessible_names(ui, qapp):
    _, w = ui
    focusables = [c.button for c in w.cards.values()] + [c.info_btn for c in w.cards.values()]
    focusables += [w.strength, w.dimming, w.reset_btn]
    for widget in focusables:
        assert widget.focusPolicy() & Qt.FocusPolicy.TabFocus
        assert widget.accessibleName()
    assert w.reset_shortcut.key().toString() == "Ctrl+R"
    # Tab runs card → its info button → next card; the last card's info → sliders → Reset
    w.activateWindow()
    w.cards["daylight"].button.setFocus()
    qapp.processEvents()
    order = []
    for _ in range(19):
        QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Tab)
        order.append(QApplication.focusWidget())
    c = w.cards
    assert order[:4] == [c["daylight"].info_btn, c["warm_ivory"].button, c["warm_ivory"].info_btn, c["amber"].button]
    # Monochrome's card button is disabled, so Tab goes from Violet's info to Monochrome's info
    i = order.index(c["violet"].info_btn)
    assert order[i + 1] is c["monochrome"].info_btn
    assert order[i + 2:i + 5] == [w.strength, w.dimming, w.reset_btn]


def test_a17_arrow_keys_move_through_grid_and_enter_applies(ui, qapp, mock, baseline):
    controller, w = ui
    w.activateWindow()
    w.cards["daylight"].button.setFocus()
    qapp.processEvents()
    QTest.keyClick(w.cards["daylight"].button, Qt.Key.Key_Right)
    assert QApplication.focusWidget() is w.cards["warm_ivory"].button
    QTest.keyClick(w.cards["warm_ivory"].button, Qt.Key.Key_Down)
    assert QApplication.focusWidget() is w.cards["ocean_blue"].button
    QTest.keyClick(w.cards["ocean_blue"].button, Qt.Key.Key_Right)
    QTest.keyClick(w.cards["violet"].button, Qt.Key.Key_Right)
    # Monochrome cannot be applied, so focus lands on its information button
    assert QApplication.focusWidget() is w.cards["monochrome"].info_btn
    w.cards["amber"].button.setFocus()
    QTest.keyClick(w.cards["amber"].button, Qt.Key.Key_Return)
    qapp.processEvents()
    assert controller.view().preset_key == "amber"
    assert ramps(mock) == expected(baseline, get_preset("amber").settings(0.35))


def test_readable_contrast():
    for fg, bg, where in theme.TEXT_PAIRS:
        assert theme.contrast_ratio(fg, bg) >= 4.5, where


def test_controls_disabled_when_display_changes_unavailable(qapp, spec, journal_dir, mock):
    mock.set_environment(False, "Wayland session detected")
    client, controller, w = _open(qapp, spec, journal_dir, 0)
    try:
        assert not any(c.button.isEnabled() for c in w.cards.values())
        assert not w.strength.isEnabled() and not w.dimming.isEnabled()
        assert all(c.info_btn.isEnabled() for c in w.cards.values())  # reading still works
        assert "Wayland" in w.banner.text()
    finally:
        controller.shutdown()
        w.close()


def test_close_restores(qapp, spec, journal_dir, mock, baseline):
    client, controller, w = build(spec, journal_dir)
    w.show()
    controller.start()
    controller.select_preset("violet")
    QTest.qWait(450)
    assert ramps(mock) != baseline
    controller.shutdown()  # what aboutToQuit does on window close
    w.close()
    assert ramps(mock) == baseline
    assert client.proc.returncode == 0


def test_display_selector_shown_for_two_displays(ui, qapp, mock, baseline):
    controller, w = ui
    assert w.display_row.isVisibleTo(w) and not w.units_label.isVisibleTo(w)
    labels = [w.display_box.itemText(i) for i in range(w.display_box.count())]
    assert labels == ["All displays", "MOCK-eDP-1", "MOCK-DP-1 + MOCK-HDMI-1 (mirrored)"]
    w.cards["amber"].button.click()
    w.display_box.setCurrentIndex(1)
    w.display_box.activated.emit(1)
    qapp.processEvents()
    assert mock.current_ramp(63) == compute_ramp(baseline[63], get_preset("amber").settings(0.35))
    assert mock.current_ramp(64) == baseline[64]


def test_display_selector_hidden_with_one_display(qapp, spec, journal_dir, mock):
    mock.set_topology([o for o in mock.outputs() if o.crtc_id == 63])
    client, controller, w = _open(qapp, spec, journal_dir, 0)
    try:
        assert not w.display_row.isVisibleTo(w)
        assert w.units_label.isVisibleTo(w) and "MOCK-eDP-1" in w.units_label.text()
    finally:
        controller.shutdown()
        w.close()


def test_hotplug_through_real_watchdog(qapp, spec, journal_dir, mock, baseline):
    from chroma.models import Output

    client, controller, w = build(spec, journal_dir, transition_seconds=0, topology_interval=0.1)
    w.show()
    controller.start()
    try:
        w.cards["amber"].button.click()
        new65 = mock.current_ramp(64)
        mock.set_topology(mock.outputs() + [Output("MOCK-DP-2", 65, 256, 104, "")], {65: new65})
        QTest.qWait(400)  # the watchdog notices on its own
        controller.heartbeat()  # what the GUI's heartbeat timer does every 2 s
        qapp.processEvents()
        assert w.display_box.count() == 4 and "MOCK-DP-2" in w.banner.text()
        assert mock.current_ramp(65) == compute_ramp(new65, get_preset("amber").settings(0.35))
    finally:
        controller.shutdown()
        w.close()
    assert ramps(mock) == baseline


def test_intensity_choice_saved_to_settings_file(ui, qapp, tmp_path):
    import json

    controller, w = ui
    w.cards["violet"].button.click()
    w.strength.setValue(55)
    w._commit_strength()
    qapp.processEvents()
    config = tmp_path / "config" / "chroma"
    doc = json.loads((config / "settings-mock.json").read_text())
    assert doc["strength"] == 0.55 and doc["last_preset"] == "violet"
    assert not (config / "settings.json").exists()  # the real display's file is untouched


def test_window_starts_the_way_it_was_left(qapp, spec, journal_dir, mock, baseline):
    client, controller, w = _open(qapp, spec, journal_dir, 0.3)
    w.cards["deep_red"].button.click()
    QTest.qWait(500)
    controller.shutdown()
    w.close()
    assert ramps(mock) == baseline
    client, controller, w = _open(qapp, spec, journal_dir, 0.3)  # next start: fades back in
    try:
        QTest.qWait(500)
        assert w.cards["deep_red"].button.isChecked()
        assert "restored from last time" in w.banner.text()
        assert ramps(mock) == expected(baseline, get_preset("deep_red").settings(0.35))
    finally:
        controller.shutdown()
        w.close()


# --- 0.4: options, schedule line, tray (owner rule: nothing new unless turned on) -------


def _open_with(qapp, spec, journal_dir, **kw):
    client, controller, window = build(spec, journal_dir, transition_seconds=0, **kw)
    window.show()
    controller.start()
    qapp.processEvents()
    return client, controller, window


def test_nothing_new_is_visible_by_default(ui):
    controller, w = ui
    assert w.options_btn.isVisibleTo(w)
    for hidden in (w.schedule_row, w.resume_filters_btn, w.resume_schedule_btn):
        assert not hidden.isVisibleTo(w)
    assert w.tray is not None and not w.tray.active


def test_options_dialog_turns_the_schedule_on(qapp, spec, journal_dir, mock, baseline):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    client, controller, w = _open_with(qapp, spec, journal_dir, tray_available=False)
    controller._now = lambda: datetime(2026, 6, 10, 22, 0, tzinfo=ZoneInfo("Europe/Stockholm"))
    try:
        w.open_options()
        d = w.options_dialog
        assert not d.schedule_on.isChecked() and not d.rows["evening"][0].isEnabled()
        assert not d.tray_on.isEnabled()  # no system tray here
        d.schedule_on.setChecked(True)
        d.rows["evening"][2].setValue(60)
        d.accept()
        qapp.processEvents()
        assert controller.schedule.enabled and controller.schedule.evening_strength == 0.6
        assert w.schedule_row.isVisibleTo(w)
        assert w.schedule_label.text() == "Schedule: Amber now, Daylight at 08:00."
        assert mock.current_ramp(63) == expected(baseline, get_preset("amber").settings(0.6))[63]
    finally:
        controller.shutdown()
        w.close()


def test_options_dialog_refuses_equal_times(ui, qapp):
    from PySide6.QtCore import QTime

    controller, w = ui
    w.open_options()
    d = w.options_dialog
    d.schedule_on.setChecked(True)
    d.rows["morning"][0].setTime(QTime(21, 0))
    d.accept()
    assert d.error.isVisibleTo(d) and "different times" in d.error.text()
    assert not controller.schedule.enabled
    d.reject()


def test_reset_with_schedule_shows_resume_schedule(ui, qapp):
    controller, w = ui
    controller.set_schedule({"enabled": True})
    w.reset_btn.click()
    qapp.processEvents()
    assert w.schedule_label.text() == "Schedule paused after Reset."
    assert w.resume_schedule_btn.isVisibleTo(w)
    w.resume_schedule_btn.click()
    qapp.processEvents()
    assert not w.resume_schedule_btn.isVisibleTo(w) and not controller.schedule.paused


def test_tray_menu_pause_resume_and_reset(qapp, spec, journal_dir, mock, baseline):
    client, controller, w = _open_with(qapp, spec, journal_dir, tray_available=True)
    tray = w.tray
    try:
        w.cards["amber"].button.click()
        tray.pause_action.trigger()
        qapp.processEvents()
        assert ramps(mock) == baseline and tray.pause_action.text() == "Resume filters"
        assert w.resume_filters_btn.isVisibleTo(w)
        tray.pause_action.trigger()
        qapp.processEvents()
        assert ramps(mock) == expected(baseline, get_preset("amber").settings(0.35))
        tray.reset_action.trigger()
        qapp.processEvents()
        assert ramps(mock) == baseline and controller.view().preset_key is None
        assert not tray.pause_action.isEnabled()  # nothing to pause
    finally:
        controller.shutdown()
        w.close()


def test_tray_on_closing_hides_and_quit_ends(qapp, spec, journal_dir, mock, baseline):
    client, controller, w = _open_with(qapp, spec, journal_dir, tray_available=True)
    quits = []
    w.tray._quit_app = lambda: quits.append(1)
    try:
        w.cards["amber"].button.click()
        controller.set_tray_enabled(True)
        qapp.processEvents()
        assert w.tray.active and not qapp.quitOnLastWindowClosed()
        w.close()
        qapp.processEvents()
        assert not w.isVisible()  # hidden, not closed
        assert controller.view().session_state == "ready"  # still running, filter kept
        assert ramps(mock) == expected(baseline, get_preset("amber").settings(0.35))
        w.tray.show_action.trigger()
        assert w.isVisible()
        w.tray.quit_action.trigger()
        assert quits == [1]
        controller.set_tray_enabled(False)  # tray off again: closing quits
        qapp.processEvents()
        assert not w.tray.active and qapp.quitOnLastWindowClosed()
    finally:
        controller.shutdown()
        w.close()
        qapp.setQuitOnLastWindowClosed(True)


HIDPI_SCRIPT = r"""
import os, sys
from pathlib import Path
from PySide6.QtWidgets import QApplication
from chroma.app import build
from chroma.backends import BackendSpec
app = QApplication([])
client, ctl, w = build(BackendSpec("mock", sys.argv[1]), Path(sys.argv[2]), transition_seconds=0)
w.show()
ctl.start()
app.processEvents()
img = w.grab()
cards = list(w.cards.values())
ok = all(c.isVisible() and c.width() > 0 for c in cards)
print(w.devicePixelRatio(), img.devicePixelRatio(), img.width() == round(w.width() * 2), ok, flush=True)
ctl.shutdown()
"""


def test_a17_high_dpi_scaling(mock_path, mock, journal_dir):
    import os
    import subprocess
    import sys

    env = dict(os.environ, QT_SCALE_FACTOR="2")
    out = subprocess.run([sys.executable, "-c", HIDPI_SCRIPT, str(mock_path), str(journal_dir)],
                         env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    dpr, img_dpr, doubled, visible = out.stdout.split()
    assert float(dpr) == 2.0 and float(img_dpr) == 2.0
    assert doubled == "True" and visible == "True"


GUI_SIGNAL_SCRIPT = r"""
import sys
from pathlib import Path
from PySide6.QtWidgets import QApplication
from chroma.app import build, _install_unix_signal_bridge
from chroma.backends import BackendSpec
app = QApplication([])
_install_unix_signal_bridge(app)
client, ctl, w = build(BackendSpec("mock", sys.argv[1]), Path(sys.argv[2]), transition_seconds=0)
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
