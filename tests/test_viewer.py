"""Viewer tests: EventLog model + offscreen GUI smoke test (no LSL network needed).

Run with: python tests/test_viewer.py   (set VIEWER_SNAPSHOT=path.png to save a screenshot)
"""
import csv
import os
import sys
import tempfile
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from psychopy_lsl_events.protocol import EventFlag, EventMarker, encode_marker, new_uuid  # noqa: E402


def _m(cls, uuid, flag, parent=None, task=None, response=None):
    return encode_marker(EventMarker(cls, uuid, flag, task or {}, response or {}, parent))


def _session():
    """A block with two trials (one still open), a block modifier, and a junk marker."""
    blk, t1, t2 = new_uuid(), new_uuid(), new_uuid()
    return blk, t1, t2, [
        (_m("FlankerBlock", blk, "start", task={"block": 1}), 100.0),
        (_m("FlankerTrial", t1, "start", blk, task={"congruent": True}), 100.0),
        (_m("FlankerTrial", t1, "end", response={"rt": 0.45, "correct": True}), 100.45),
        (_m("FlankerTrial", t2, "start", blk, task={"congruent": False}), 101.0),
        ("Task started", 101.2),
        (_m("FlankerBlock", blk, "end"), 120.0),
        (_m("FlankerBlock", blk, "mod", response={"accuracy": 0.9}), 120.5),
    ]


def test_event_log():
    from psychopy_lsl_events.viewer import EventLog
    blk, t1, t2, markers = _session()
    log = EventLog(t0=95.0)
    news = [log.add(p, ts)[1] for p, ts in markers]
    assert news == [True, True, False, True, False, False, False]
    assert log.order == [blk, t1, t2]
    assert log.lanes() == ["FlankerBlock", "FlankerTrial"]
    assert (log.depth(blk), log.depth(t1)) == (0, 1)
    assert log.rel(log.events[t1].onset) == 5.0
    assert abs(log.events[t1].duration - 0.45) < 1e-9
    assert [r.event_uuid for r in log.open_events()] == [t2]
    assert log.events[blk].response == {"accuracy": 0.9} and len(log.collector.unparsed) == 1
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "ev.csv")
        log.to_csv(path)
        rows = list(csv.DictReader(open(path)))
    assert [r["duration_s"] for r in rows] == ["20.0000", "0.4500", ""]
    assert rows[1]["parent_uuid"] == blk and rows[1]["depth"] == "1"


def test_window_offscreen():
    from psychopy_lsl_events import viewer
    from psychopy_lsl_events.viewer import QtWidgets
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    win = viewer.ViewerWindow("NoSuchStream", window_s=0, auto_connect=False)
    win.resize(1100, 650)
    win.show()
    blk, t1, t2, markers = _session()
    win.log.t0 = 95.0
    win.on_markers(markers[:4])
    assert win.table.rowCount() == 3
    assert win.table.item(1, 0).text().strip() == "FlankerTrial"
    assert win.table.item(1, 2).text() == "0.450" and win.table.item(2, 2).text() == "…"
    assert win.table.item(0, 2).text() == "…"  # block still open
    win.on_markers(markers[4:])
    assert win.table.item(0, 2).text() == "20.000" and "accuracy=0.9" in win.table.item(0, 4).text()
    assert "1 unparsed" in win.countLabel.text()
    assert "[plain/unparsed marker] Task started" in win.rawText.toPlainText()
    win.timeline.now_rel = 30.0
    win.select_event(t1)
    assert win.timeline.selected == t1
    img = win.grab()
    assert len(win.timeline._hits) == 3
    assert len(win.timeline._raw_hits) == 1
    rect, raw = win.timeline._raw_hits[0]
    assert raw[1] == "Task started"
    expected_x = (win.timeline.LABEL_W + 6.2 / 30.0 *
                  (win.timeline.width() - win.timeline.PAD - win.timeline.LABEL_W))
    assert abs(rect.center().x() - expected_x) < 0.01
    assert win.timeline._raw_hit(rect.center())[1] == "Task started"
    timeline_image = win.timeline.grab().toImage()
    scale = timeline_image.devicePixelRatio()
    pixel = timeline_image.pixelColor(round(expected_x * scale), round(rect.center().y() * scale))
    assert pixel.blue() > pixel.red() + 40
    if os.environ.get("VIEWER_SNAPSHOT"):
        img.save(os.environ["VIEWER_SNAPSHOT"])
    win.close()


def test_raw_only_timeline_and_clear():
    from psychopy_lsl_events.viewer import EventLog, TimelineWidget, QtWidgets

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    log = EventLog(t0=100.0)
    log.add("<first>", 102.0)
    log.add("out of window", 120.0)
    timeline = TimelineWidget(log)
    timeline.resize(800, 200)
    timeline.window_s = 10
    timeline.now_rel = 5
    timeline.show()
    timeline.grab()
    assert [raw[1] for _, raw in timeline._raw_hits] == ["<first>"]
    assert not timeline._hits and not log.events
    event = Mock()
    event.position.return_value = timeline._raw_hits[0][0].center()
    with patch.object(QtWidgets.QToolTip, "showText") as tooltip:
        timeline.mouseMoveEvent(event)
    assert "&lt;first&gt;" in tooltip.call_args.args[1]
    log.clear()
    timeline.grab()
    assert not timeline._raw_hits
    timeline.close()


def test_window_close_stops_bridge_process():
    from psychopy_lsl_events.viewer import QtCore, QtWidgets, ViewerWindow

    if sys.platform != "darwin":
        return
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    win = ViewerWindow("NoSuchStream", auto_connect=False)
    win._bridge = QtCore.QProcess(win)
    win._bridge.start(sys.executable, [
        "-u", "-c",
        "import signal; signal.signal(signal.SIGINT, lambda *_: exit(0)); "
        "print('ready', flush=True); signal.pause()",
    ])
    assert win._bridge.waitForStarted(5000)
    assert win._bridge.waitForReadyRead(5000)
    win.close()
    assert win._bridge.state() == QtCore.QProcess.ProcessState.NotRunning


def test_window_close_stops_windows_bridge_process():
    from psychopy_lsl_events.viewer import QtCore, QtWidgets, ViewerWindow

    if sys.platform != "win32":
        return
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    win = ViewerWindow("NoSuchStream", auto_connect=False)
    win.start_iphone_bridge()
    assert win._bridge.waitForStarted(5000)
    assert win._bridge.waitForReadyRead(10000)
    win.close()
    assert win._bridge.state() == QtCore.QProcess.ProcessState.NotRunning
    assert win._bridge.exitCode() == 0


def test_iphone_bridge_mode_starts_on_supported_platforms():
    from psychopy_lsl_events import viewer

    for platform in ("win32", "darwin"):
        with (patch.object(viewer.sys, "platform", platform),
              patch.object(viewer.QtWidgets, "QApplication") as application,
              patch.object(viewer, "ViewerWindow") as window):
            application.instance.return_value = None
            application.return_value.exec.return_value = 0
            assert viewer.main(["--iphone-bridge"]) == 0
            window.assert_called_once_with("iPhoneMarkers", 60.0, auto_connect=True)
            window.return_value.start_iphone_bridge.assert_called_once()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
