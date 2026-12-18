"""Real-time viewer for ``lsl-json-events`` marker streams.

Connects to an LSL marker stream and decodes the start/end/mod messages. It shows:

* a timeline (top): one lane per event class, nested classes below their parents; open events
  grow until their ``end`` marker arrives, and ``mod`` markers are drawn as small triangles
* an event table: event, onset, duration (filled in on ``end``), task/response metadata, parent, UUID
* the raw marker log

Run with ``lsl-events-viewer`` or ``python -m psychopy_lsl_events.viewer``.
``--demo`` also starts a simulated Flanker sender, so you can try the viewer without PsychoPy.
"""
from __future__ import annotations

import argparse
import csv
import html
import importlib.util
import json
import os
import random
import signal
import sys
import threading
from typing import Optional

try:
    from PyQt6 import QtCore, QtGui, QtWidgets
    Signal = QtCore.pyqtSignal
except ImportError:  # pragma: no cover - depends on the installed binding
    try:
        from PySide6 import QtCore, QtGui, QtWidgets
        Signal = QtCore.Signal
    except ImportError:
        from PyQt5 import QtCore, QtGui, QtWidgets
        Signal = QtCore.pyqtSignal

import pylsl

from .protocol import (
    PROTOCOL_NAME,
    EventCollector,
    EventFlag,
    EventMarker,
    encode_marker,
    make_stream_info,
    new_uuid,
)

Qt = QtCore.Qt
DEFAULT_STREAM = "PsychoPyEvents"
DEMO_STREAM = "PsychoPyEventsDemo"


# --------------------------------------------------------------------------------------------
# Model (no Qt)
# --------------------------------------------------------------------------------------------
class EventLog:
    """Accumulates decoded markers. Times are reported relative to ``t0`` (LSL clock)."""

    def __init__(self, t0: Optional[float] = None):
        self.clear(t0)

    def clear(self, t0: Optional[float] = None):
        self.collector = EventCollector()
        self.order: list[str] = []  # event UUIDs in first-seen order (= table rows)
        self.raw: list[tuple] = []  # (timestamp, payload, EventMarker or None)
        self.classes: list[str] = []  # event classes in first-seen order
        self.t0 = t0

    @property
    def events(self):
        return self.collector.events

    def add(self, payload, timestamp: float):
        """Decode one marker. Returns ``(marker or None, is_new_event)``."""
        if self.t0 is None:
            self.t0 = timestamp
        n_before = len(self.collector.events)
        marker = self.collector.add(payload, timestamp)
        self.raw.append((timestamp, payload, marker))
        if marker is None:
            return None, False
        is_new = len(self.collector.events) > n_before
        if is_new:
            self.order.append(marker.event_uuid)
            if marker.event_class not in self.classes:
                self.classes.append(marker.event_class)
        return marker, is_new

    def rel(self, timestamp: Optional[float]) -> Optional[float]:
        return None if timestamp is None or self.t0 is None else timestamp - self.t0

    def depth(self, event_uuid: str) -> int:
        """Nesting level: 0 for top-level events, 1 for their children, ..."""
        d, rec = 0, self.events.get(event_uuid)
        while rec is not None and rec.parent_uuid and d < 32:
            d += 1
            rec = self.events.get(rec.parent_uuid)
        return d

    def lanes(self) -> list[str]:
        """Event classes ordered by nesting level, then first appearance."""
        level: dict[str, int] = {}
        for u in self.order:
            cls = self.events[u].event_class
            level[cls] = min(level.get(cls, 99), self.depth(u))
        return sorted(self.classes, key=lambda c: (level.get(c, 99), self.classes.index(c)))

    def open_events(self) -> list:
        return [self.events[u] for u in self.order
                if self.events[u].onset is not None and self.events[u].offset is None]

    def to_csv(self, path: str):
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["event_class", "uuid", "parent_uuid", "depth", "onset_s", "offset_s",
                        "duration_s", "onset_lsl", "offset_lsl", "task", "response"])
            for u in self.order:
                r = self.events[u]
                w.writerow([r.event_class, r.event_uuid, r.parent_uuid or "", self.depth(u),
                            _fmt(self.rel(r.onset), 4), _fmt(self.rel(r.offset), 4),
                            _fmt(r.duration, 4), _fmt(r.onset, 6), _fmt(r.offset, 6),
                            json.dumps(r.task), json.dumps(r.response)])


def _fmt(value: Optional[float], digits: int = 3) -> str:
    return "" if value is None else f"{value:.{digits}f}"


def _compact(d: dict) -> str:
    return ", ".join(f"{k}={json.dumps(v)}" for k, v in d.items())


# --------------------------------------------------------------------------------------------
# LSL threads
# --------------------------------------------------------------------------------------------
class ResolveThread(QtCore.QThread):
    """Finds irregular-rate string streams (marker streams) on the network."""
    found = Signal(list)

    def run(self):
        try:
            infos = pylsl.resolve_streams(wait_time=1.0)
        except Exception:  # noqa: BLE001
            infos = []
        self.found.emit([i for i in infos if i.channel_format() == pylsl.cf_string
                         and i.nominal_srate() == pylsl.IRREGULAR_RATE])


class InletThread(QtCore.QThread):
    received = Signal(list)  # [(payload, timestamp), ...]
    status = Signal(str)
    lost = Signal()

    def __init__(self, info, parent=None):
        super().__init__(parent)
        self.info = info
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        name = self.info.name()
        try:
            # clocksync maps the sender's timestamps onto this computer's LSL clock. No dejitter:
            # marker timing is irregular by design.
            inlet = pylsl.StreamInlet(self.info, max_buflen=360, recover=True,
                                      processing_flags=pylsl.proc_clocksync)
            inlet.open_stream(timeout=5.0)
        except Exception as e:  # noqa: BLE001
            self.status.emit(f"Could not open '{name}': {e}")
            self.lost.emit()
            return
        try:
            desc = inlet.info(timeout=2.0).desc()
            proto, ver = desc.child_value("protocol"), desc.child_value("protocol_version")
        except Exception:  # noqa: BLE001
            proto, ver = "", ""
        note = (f"protocol {proto} v{ver}" if proto == PROTOCOL_NAME
                else "standard or mixed marker stream")
        self.status.emit(f"Connected to '{name}' on {self.info.hostname()} ({note})")
        while not self._stop:
            try:
                samples, stamps = inlet.pull_chunk(timeout=0.1)
            except Exception as e:  # noqa: BLE001  (pylsl LostError)
                self.status.emit(f"Stream '{name}' lost: {e}")
                self.lost.emit()
                break
            if samples:
                self.received.emit([(s[0], ts) for s, ts in zip(samples, stamps)])
        try:
            inlet.close_stream()
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------------------------------------------
# Timeline
# --------------------------------------------------------------------------------------------
_NICE_STEPS = [0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600]


class TimelineWidget(QtWidgets.QWidget):
    eventClicked = Signal(str)

    LABEL_W = 130
    AXIS_H = 22
    PAD = 6

    def __init__(self, log: EventLog, parent=None):
        super().__init__(parent)
        self.log = log
        self.window_s = 60.0  # 0 = show everything
        self.now_rel = 0.0
        self.live = False
        self.selected: Optional[str] = None
        self._colors: dict[str, QtGui.QColor] = {}
        self._hits: list[tuple] = []  # (QRectF, uuid)
        self._raw_hits: list[tuple] = []  # (QRectF, (timestamp, payload, error))
        self.setMouseTracking(True)
        self.setMinimumHeight(140)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding,
                           QtWidgets.QSizePolicy.Policy.Expanding)

    def color(self, cls: str) -> QtGui.QColor:
        if cls not in self._colors:
            hue = int((len(self._colors) * 0.618034 % 1.0) * 359)
            self._colors[cls] = QtGui.QColor.fromHsv(hue, 150, 215)
        return self._colors[cls]

    def time_range(self) -> tuple[float, float]:
        end = max(self.now_rel, 0.0)
        if self.window_s > 0:
            return (0.0, self.window_s) if end < self.window_s else (end - self.window_s, end)
        return 0.0, max(end, 10.0)

    @staticmethod
    def _tick_label(t: float, step: float) -> str:
        if step >= 60:
            return f"{int(t // 60)}:{int(t % 60):02d}"
        return f"{t:.1f}" if step < 1 else f"{t:.0f}"

    def paintEvent(self, _event):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        p.fillRect(self.rect(), pal.color(QtGui.QPalette.ColorRole.Base))
        text_col = pal.color(QtGui.QPalette.ColorRole.Text)
        grid_col = QtGui.QColor(text_col)
        grid_col.setAlpha(40)

        lanes = self.log.lanes()
        display_lanes = lanes + (["Raw markers"] if self.log.collector.unparsed else [])
        lane_idx = {c: i for i, c in enumerate(lanes)}
        x0, x1 = float(self.LABEL_W), float(self.width() - self.PAD)
        top, bottom = float(self.PAD), float(self.height() - self.AXIS_H)
        lane_h = min(30.0, (bottom - top) / max(1, len(display_lanes)))
        t_start, t_end = self.time_range()
        span = max(t_end - t_start, 1e-6)

        def X(t):
            return x0 + (t - t_start) / span * (x1 - x0)

        # lanes + labels
        for i, cls in enumerate(display_lanes):
            y = top + i * lane_h
            if i % 2:
                p.fillRect(QtCore.QRectF(0, y, self.width(), lane_h), grid_col)
            p.setPen(text_col)
            label = self.fontMetrics().elidedText(cls, Qt.TextElideMode.ElideRight, self.LABEL_W - 12)
            p.drawText(QtCore.QRectF(6, y, self.LABEL_W - 10, lane_h),
                       int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), label)
        if not display_lanes:
            p.setPen(text_col)
            p.drawText(QtCore.QRectF(x0, top, x1 - x0, bottom - top), int(Qt.AlignmentFlag.AlignCenter),
                       "Waiting for event markers…")

        # time grid + axis
        step = next((s for s in _NICE_STEPS if (x1 - x0) / span * s >= 70), _NICE_STEPS[-1])
        t = (int(t_start / step) + (t_start > 0)) * step
        while t <= t_end + 1e-9:
            x = X(t)
            p.setPen(QtGui.QPen(grid_col, 1))
            p.drawLine(QtCore.QPointF(x, top), QtCore.QPointF(x, bottom))
            p.setPen(text_col)
            p.drawText(QtCore.QRectF(x - 40, bottom + 2, 80, self.AXIS_H - 4),
                       int(Qt.AlignmentFlag.AlignCenter), self._tick_label(t, step))
            t += step
        p.setPen(QtGui.QPen(text_col, 1))
        p.drawLine(QtCore.QPointF(x0, bottom), QtCore.QPointF(x1, bottom))

        # events
        p.setClipRect(QtCore.QRectF(x0, 0, x1 - x0 + 1, self.height()))
        self._hits = []
        for u in self.log.order:
            rec = self.log.events[u]
            i = lane_idx.get(rec.event_class)
            if i is None:
                continue
            y = top + i * lane_h
            col = self.color(rec.event_class)
            on, off = self.log.rel(rec.onset), self.log.rel(rec.offset)
            if on is not None or off is not None:
                a = on if on is not None else t_start  # start missed (connected mid-event)
                b = off if off is not None else max(self.now_rel, a)  # still open
                if b >= t_start and a <= t_end:
                    xa, xb = max(X(a), x0 - 2), min(X(b), x1 + 2)
                    rect = QtCore.QRectF(xa, y + 3, max(xb - xa, 2.0), lane_h - 6)
                    fill = QtGui.QColor(col)
                    if off is None:
                        fill.setAlpha(110)
                    brush = QtGui.QBrush(fill, Qt.BrushStyle.BDiagPattern if on is None
                                         else Qt.BrushStyle.SolidPattern)
                    pen = QtGui.QPen(col.darker(150), 1,
                                     Qt.PenStyle.DashLine if off is None else Qt.PenStyle.SolidLine)
                    if u == self.selected:
                        pen = QtGui.QPen(text_col, 2.5)
                    p.setPen(pen)
                    p.setBrush(brush)
                    p.drawRoundedRect(rect, 3, 3)
                    self._hits.append((rect, u))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col.darker(170))
            for tm in rec.modified_at:
                x = X(self.log.rel(tm))
                p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x - 4, y + 1), QtCore.QPointF(x + 4, y + 1),
                                               QtCore.QPointF(x, y + 8)]))
        if self.live:
            p.setPen(QtGui.QPen(QtGui.QColor(220, 50, 50), 1.5))
            x = X(self.now_rel)
            p.drawLine(QtCore.QPointF(x, top), QtCore.QPointF(x, bottom))
        self._raw_hits = []
        if self.log.collector.unparsed:
            y = top + len(lanes) * lane_h
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
            p.setPen(QtGui.QPen(QtGui.QColor(40, 100, 200), 2))
            for raw in self.log.collector.unparsed:
                t = self.log.rel(raw[0])
                if t is not None and t_start <= t <= t_end:
                    x = X(t)
                    p.drawLine(QtCore.QPointF(x, y + 3), QtCore.QPointF(x, y + lane_h - 3))
                    self._raw_hits.append((QtCore.QRectF(x - 3, y + 3, 6, lane_h - 6), raw))
        p.end()

    def _hit(self, pos) -> Optional[str]:
        pt = QtCore.QPointF(pos)
        for rect, u in reversed(self._hits):
            if rect.adjusted(-2, 0, 2, 0).contains(pt):
                return u
        return None

    def _raw_hit(self, pos):
        pt = QtCore.QPointF(pos)
        for rect, raw in reversed(self._raw_hits):
            if rect.contains(pt):
                return raw
        return None

    @staticmethod
    def _pos(event):
        return event.position().toPoint() if hasattr(event, "position") else event.pos()

    def mouseMoveEvent(self, event):
        pos = self._pos(event)
        u = self._hit(pos)
        if u is None:
            raw = self._raw_hit(pos)
            if raw is None:
                QtWidgets.QToolTip.hideText()
            else:
                timestamp, payload, _ = raw
                text = f"<b>Raw marker</b><br>time: {_fmt(self.log.rel(timestamp))} s<br>{html.escape(str(payload))}"
                QtWidgets.QToolTip.showText(self.mapToGlobal(pos), text, self)
            return
        r, log = self.log.events[u], self.log
        lines = [f"<b>{r.event_class}</b>  <small>{r.event_uuid[:8]}</small>",
                 f"onset: {_fmt(log.rel(r.onset)) or '?'} s",
                 f"duration: {_fmt(r.duration) or '(open)'} s"]
        if r.task:
            lines.append(f"task: {_compact(r.task)}")
        if r.response:
            lines.append(f"response: {_compact(r.response)}")
        QtWidgets.QToolTip.showText(self.mapToGlobal(pos), "<br>".join(lines), self)

    def mousePressEvent(self, event):
        u = self._hit(self._pos(event))
        if u is not None:
            self.eventClicked.emit(u)


# --------------------------------------------------------------------------------------------
# Main window
# --------------------------------------------------------------------------------------------
COLUMNS = ["Event", "Onset (s)", "Duration (s)", "Task", "Response", "Parent", "UUID"]


class ViewerWindow(QtWidgets.QMainWindow):
    def __init__(self, stream_name: str = DEFAULT_STREAM, window_s: float = 60.0,
                 auto_connect: bool = True):
        super().__init__()
        self.setWindowTitle("LSL Event Viewer")
        self.target_name = stream_name
        self.auto_connect = auto_connect
        self.log = EventLog()
        self._rows: dict[str, int] = {}
        self._inlet: Optional[InletThread] = None
        self._resolver: Optional[ResolveThread] = None
        self._connected_name = ""
        self._bridge: Optional[QtCore.QProcess] = None

        # toolbar
        tb = self.addToolBar("Stream")
        tb.setMovable(False)
        tb.addWidget(QtWidgets.QLabel(" Stream: "))
        self.streamCombo = QtWidgets.QComboBox()
        self.streamCombo.setMinimumWidth(280)
        tb.addWidget(self.streamCombo)
        self.refreshBtn = QtWidgets.QPushButton("Refresh")
        self.refreshBtn.clicked.connect(self.refresh_streams)
        tb.addWidget(self.refreshBtn)
        self.connectBtn = QtWidgets.QPushButton("Connect")
        self.connectBtn.setCheckable(True)
        self.connectBtn.clicked.connect(self._on_connect_clicked)
        tb.addWidget(self.connectBtn)
        tb.addSeparator()
        tb.addWidget(QtWidgets.QLabel(" Window: "))
        self.windowSpin = QtWidgets.QDoubleSpinBox()
        self.windowSpin.setRange(0, 24 * 3600)
        self.windowSpin.setDecimals(0)
        self.windowSpin.setSingleStep(10)
        self.windowSpin.setSuffix(" s")
        self.windowSpin.setSpecialValueText("All")
        self.windowSpin.setValue(window_s)
        tb.addWidget(self.windowSpin)
        tb.addSeparator()
        clearBtn = QtWidgets.QPushButton("Clear")
        clearBtn.clicked.connect(self.clear)
        tb.addWidget(clearBtn)
        saveBtn = QtWidgets.QPushButton("Save CSV…")
        saveBtn.clicked.connect(self.save_csv)
        tb.addWidget(saveBtn)

        # timeline + table/raw tabs
        self.timeline = TimelineWidget(self.log)
        self.windowSpin.valueChanged.connect(self._on_window_changed)
        self._on_window_changed(window_s)
        self.table = QtWidgets.QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        hdr = self.table.horizontalHeader()
        for c, w in enumerate([170, 85, 95, 300, 300, 80, 80]):
            self.table.setColumnWidth(c, w)
        hdr.setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._on_table_selection)
        self.timeline.eventClicked.connect(self.select_event)
        self.rawText = QtWidgets.QPlainTextEdit()
        self.rawText.setReadOnly(True)
        self.rawText.setMaximumBlockCount(20000)
        self.rawText.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.SystemFont.FixedFont))
        tabs = QtWidgets.QTabWidget()
        tabs.addTab(self.table, "Events")
        tabs.addTab(self.rawText, "Raw markers")
        split = QtWidgets.QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.timeline)
        split.addWidget(tabs)
        split.setSizes([260, 440])
        self.setCentralWidget(split)
        self.statusLabel = QtWidgets.QLabel("Not connected")
        self.countLabel = QtWidgets.QLabel("")
        self.statusBar().addWidget(self.statusLabel, 1)
        self.statusBar().addPermanentWidget(self.countLabel)
        self.bridgeLabel = QtWidgets.QLabel("")
        self.statusBar().addPermanentWidget(self.bridgeLabel)

        self._frameTimer = QtCore.QTimer(self)
        self._frameTimer.timeout.connect(self._tick)
        self._frameTimer.start(33)
        self._pollTimer = QtCore.QTimer(self)
        self._pollTimer.timeout.connect(self._poll)
        self._pollTimer.start(2000)
        self.refresh_streams()

    # ---- streams -------------------------------------------------------------------------
    def refresh_streams(self):
        if self._resolver is not None and self._resolver.isRunning():
            return
        self.refreshBtn.setEnabled(False)
        self._resolver = ResolveThread(self)
        self._resolver.found.connect(self._on_streams_found)
        self._resolver.start()

    def start_iphone_bridge(self):
        self._bridge = QtCore.QProcess(self)
        self._bridge.setProcessChannelMode(QtCore.QProcess.ProcessChannelMode.MergedChannels)
        self._bridge.readyReadStandardOutput.connect(self._bridge_output)
        self._bridge.errorOccurred.connect(
            lambda error: self.bridgeLabel.setText(f"Bridge error: {self._bridge.errorString()}")
        )
        self._bridge.finished.connect(self._bridge_finished)
        self.bridgeLabel.setText("iPhone bridge starting…")
        args = ["-u", "-m", "psychopy_lsl_events.iphone_bridge"]
        if sys.platform == "win32":
            args.append("--parent-stdin")
        self._bridge.start(sys.executable, args)

    def _bridge_output(self):
        text = bytes(self._bridge.readAllStandardOutput()).decode("utf-8", errors="replace")
        if text.strip():
            if sys.stderr is not None:
                sys.stderr.write(text)
            self.bridgeLabel.setText(text.strip().splitlines()[-1])

    def _bridge_finished(self, exit_code, exit_status):
        self._bridge_output()
        self.bridgeLabel.setText(f"iPhone bridge stopped (exit {exit_code})")

    def _stop_iphone_bridge(self):
        if self._bridge is None or self._bridge.state() == QtCore.QProcess.ProcessState.NotRunning:
            return
        if sys.platform == "win32":
            self._bridge.closeWriteChannel()
        else:
            try:
                os.kill(self._bridge.processId(), signal.SIGINT)
            except ProcessLookupError:
                return
        if not self._bridge.waitForFinished(3000):
            self._bridge.terminate()
            if not self._bridge.waitForFinished(1000):
                self._bridge.kill()
                self._bridge.waitForFinished(1000)

    def _on_streams_found(self, infos):
        self.refreshBtn.setEnabled(True)
        current = self.streamCombo.currentData()
        current_uid = current.uid() if current is not None else None
        self.streamCombo.clear()
        infos = sorted(infos, key=lambda i: (i.name() != self.target_name, -i.created_at()))
        for info in infos:
            self.streamCombo.addItem(f"{info.name()}  [{info.type()}]  @ {info.hostname()}", info)
            if info.uid() == current_uid:
                self.streamCombo.setCurrentIndex(self.streamCombo.count() - 1)
        if current_uid is None and infos:
            self.streamCombo.setCurrentIndex(0)
        if not self.is_connected():
            if self.auto_connect and infos and infos[0].name() == self.target_name:
                self.connect_stream(infos[0])
            elif not infos:
                self.statusLabel.setText("No marker streams found; retrying…" if self.auto_connect
                                         else "No marker streams found")

    def _poll(self):
        if not self.is_connected() and self.auto_connect:
            self.refresh_streams()

    def is_connected(self) -> bool:
        return self._inlet is not None

    def _on_connect_clicked(self, checked):
        if checked:
            info = self.streamCombo.currentData()
            if info is None:
                self.connectBtn.setChecked(False)
                self.statusLabel.setText("Select a stream first (press Refresh)")
                return
            self.target_name = info.name()
            self.auto_connect = True
            self.connect_stream(info)
        else:
            self.auto_connect = False
            self.disconnect_stream("Disconnected")

    def connect_stream(self, info):
        self.disconnect_stream()
        if self.log.t0 is None:
            self.log.t0 = pylsl.local_clock()
        self._connected_name = info.name()
        self._inlet = InletThread(info, self)
        self._inlet.received.connect(self.on_markers)
        self._inlet.status.connect(self.statusLabel.setText)
        self._inlet.lost.connect(lambda: self.disconnect_stream())
        self._inlet.start()
        self.statusLabel.setText(f"Connecting to '{info.name()}'…")
        self.connectBtn.setChecked(True)
        self.connectBtn.setText("Disconnect")
        self.timeline.live = True

    def disconnect_stream(self, message: Optional[str] = None):
        if self._inlet is not None:
            self._inlet.stop()
            self._inlet.wait(2000)
            self._inlet = None
        self.connectBtn.setChecked(False)
        self.connectBtn.setText("Connect")
        self.timeline.live = False
        if message:
            self.statusLabel.setText(message)

    # ---- data ----------------------------------------------------------------------------
    def on_markers(self, items):
        sb = self.table.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 2
        lines = []
        for payload, ts in items:
            marker, is_new = self.log.add(payload, ts)
            rel = self.log.rel(ts)
            lines.append(f"{rel:10.3f}  {payload}" if marker is not None
                         else f"{rel:10.3f}  [plain/unparsed marker] {payload}")
            if marker is None:
                continue
            if is_new:
                self._rows[marker.event_uuid] = self.table.rowCount()
                self.table.insertRow(self.table.rowCount())
            self._update_row(marker.event_uuid)
        self.rawText.appendPlainText("\n".join(lines))
        if at_bottom:
            self.table.scrollToBottom()
        self._update_counts()

    def _update_row(self, event_uuid: str):
        row, rec, log = self._rows[event_uuid], self.log.events[event_uuid], self.log
        open_ = rec.onset is not None and rec.offset is None
        values = ["    " * log.depth(event_uuid) + rec.event_class,
                  _fmt(log.rel(rec.onset)) or "?", _fmt(rec.duration) or ("…" if open_ else ""),
                  _compact(rec.task), _compact(rec.response),
                  (rec.parent_uuid or "")[:8], rec.event_uuid[:8]]
        color = self.timeline.color(rec.event_class)
        for c, v in enumerate(values):
            item = self.table.item(row, c)
            if item is None:
                item = QtWidgets.QTableWidgetItem()
                self.table.setItem(row, c, item)
            item.setText(v)
            if c in (1, 2):
                item.setTextAlignment(int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
            if c in (3, 4) and v:
                item.setToolTip(v)
        self.table.item(row, 0).setData(Qt.ItemDataRole.UserRole, event_uuid)
        self.table.item(row, 0).setToolTip(rec.event_uuid)
        self.table.item(row, 0).setIcon(self._swatch(color))
        font = self.table.item(row, 2).font()
        font.setItalic(open_)
        self.table.item(row, 2).setFont(font)

    @staticmethod
    def _swatch(color: QtGui.QColor) -> QtGui.QIcon:
        pm = QtGui.QPixmap(10, 10)
        pm.fill(color)
        return QtGui.QIcon(pm)

    def _update_counts(self):
        n_open = len(self.log.open_events())
        n_bad = len(self.log.collector.unparsed)
        self.countLabel.setText(f"{len(self.log.raw)} markers · {len(self.log.order)} events · "
                                f"{n_open} open" + (f" · {n_bad} unparsed" if n_bad else ""))

    def _tick(self):
        if self.timeline.live and self.log.t0 is not None:
            self.timeline.now_rel = pylsl.local_clock() - self.log.t0
        self.timeline.update()

    def _on_window_changed(self, value):
        self.timeline.window_s = float(value)
        self.timeline.update()

    def select_event(self, event_uuid: str):
        row = self._rows.get(event_uuid)
        if row is not None:
            self.table.selectRow(row)
            self.table.scrollToItem(self.table.item(row, 0))

    def _on_table_selection(self):
        rows = self.table.selectionModel().selectedRows()
        self.timeline.selected = (self.table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
                                  if rows else None)
        self.timeline.update()

    def clear(self):
        self.log.clear(pylsl.local_clock() if self.is_connected() else None)
        self._rows.clear()
        self.table.setRowCount(0)
        self.rawText.clear()
        self.timeline.selected = None
        self.timeline.now_rel = 0.0
        self._update_counts()

    def save_csv(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save events", "lsl_events.csv",
                                                        "CSV files (*.csv)")
        if path:
            self.log.to_csv(path)
            self.statusLabel.setText(f"Saved {len(self.log.order)} events to {path}")

    def closeEvent(self, event):
        # Stop the timers first, so auto-connect can't start a new resolver while closing.
        self._pollTimer.stop()
        self._frameTimer.stop()
        self.auto_connect = False
        self.disconnect_stream()
        self._stop_iphone_bridge()
        if self._resolver is not None:
            self._resolver.wait(3000)
        super().closeEvent(event)


# --------------------------------------------------------------------------------------------
# Demo sender
# --------------------------------------------------------------------------------------------
def run_demo_sender(stop: threading.Event, name: str = DEMO_STREAM, rest_s: float = 5.0,
                    n_trials: int = 10):
    """Publish simulated Rest / FlankerBlock / FlankerTrial events until ``stop`` is set."""
    outlet = pylsl.StreamOutlet(make_stream_info(name, source_id="psychopy_lsl_events_demo"))
    rng = random.Random()

    def push(cls, uuid, flag, parent=None, task=None, response=None):
        outlet.push_sample([encode_marker(EventMarker(cls, uuid, flag, task or {}, response or {},
                                                      parent))])

    block = 0
    while not stop.is_set():
        block += 1
        rest = new_uuid()
        push("Rest", rest, EventFlag.START, task={"block": block})
        if stop.wait(rest_s):
            return
        push("Rest", rest, EventFlag.END)
        blk = new_uuid()
        push("FlankerBlock", blk, EventFlag.START, task={"block": block, "n_trials": n_trials})
        rts, correct = [], []
        for _ in range(n_trials):
            target = rng.choice(["<", ">"])
            congruent = rng.random() < 0.5
            flank = target if congruent else ("<" if target == ">" else ">")
            expected = "left" if target == "<" else "right"
            trial = new_uuid()
            push("FlankerTrial", trial, EventFlag.START, parent=blk,
                 task={"congruent": congruent, "stimulus": flank * 2 + target + flank * 2,
                       "expected": expected})
            rt = rng.uniform(0.35, 0.6) + (0 if congruent else 0.1)
            if stop.wait(rt):
                return
            ok = rng.random() < (0.95 if congruent else 0.8)
            response = expected if ok else ("right" if expected == "left" else "left")
            push("FlankerTrial", trial, EventFlag.END,
                 response={"rt": round(rt, 4), "response": response, "correct": ok})
            rts.append(rt)
            correct.append(ok)
            if stop.wait(1.0 - rt):
                return
        push("FlankerBlock", blk, EventFlag.END)
        if stop.wait(0.5):
            return
        push("FlankerBlock", blk, EventFlag.MODIFY,
             response={"mean_rt": round(sum(rts) / len(rts), 4),
                       "accuracy": round(sum(correct) / len(correct), 4)})


# --------------------------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(description="Real-time viewer for lsl-json-events marker streams.")
    ap.add_argument("--stream", default=None,
                    help=f"stream name to auto-connect to (default {DEFAULT_STREAM})")
    ap.add_argument("--window", type=float, default=60.0,
                    help="timeline window in seconds; 0 shows the whole session (default 60)")
    ap.add_argument("--no-auto-connect", action="store_true",
                    help="do not connect automatically; pick a stream and press Connect")
    sources = ap.add_mutually_exclusive_group()
    sources.add_argument("--demo", action="store_true",
                         help=f"also publish a simulated Flanker stream ('{DEMO_STREAM}') and view it")
    sources.add_argument("--iphone-bridge", action="store_true",
                         help="start the iPhone BLE-to-LSL bridge and view iPhoneMarkers")
    args = ap.parse_args(argv)

    stop = threading.Event()
    if args.demo:
        threading.Thread(target=run_demo_sender, args=(stop,), daemon=True).start()
    if args.iphone_bridge:
        if sys.platform not in ("darwin", "win32"):
            ap.error("--iphone-bridge is supported only on macOS and Windows")
        if importlib.util.find_spec("bleak") is None:
            ap.error("iPhone bridge needs bleak; install the [iphone] extra")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    win = ViewerWindow(args.stream or ("iPhoneMarkers" if args.iphone_bridge else
                                      DEMO_STREAM if args.demo else DEFAULT_STREAM),
                       args.window, auto_connect=not args.no_auto_connect)
    win.resize(1200, 760)
    win.show()
    if args.iphone_bridge:
        win.start_iphone_bridge()
    rc = app.exec()
    stop.set()
    return rc


if __name__ == "__main__":
    sys.exit(main())
