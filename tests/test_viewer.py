"""Viewer tests: EventLog model + offscreen GUI smoke test (no LSL network needed).

Run with: python tests/test_viewer.py   (set VIEWER_SNAPSHOT=path.png to save a screenshot)
"""
import csv
import os
import sys
import tempfile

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
    win.timeline.now_rel = 30.0
    win.select_event(t1)
    assert win.timeline.selected == t1
    img = win.grab()
    assert len(win.timeline._hits) == 3
    if os.environ.get("VIEWER_SNAPSHOT"):
        img.save(os.environ["VIEWER_SNAPSHOT"])
    win.close()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
