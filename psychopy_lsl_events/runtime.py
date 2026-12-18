"""Runtime used by compiled PsychoPy experiments to send LSL JSON event markers.

The Builder-generated code talks to a single module-level :class:`EventManager`
through the functions at the bottom of this module (``configure``, ``start``,
``end``, ``add_metadata``...). The manager

* lazily creates one LSL marker outlet (``cf_string``, irregular rate),
* keeps a stack of open events, so each new event automatically records the
  UUID of the innermost open event as its parent,
* can defer a ``start`` marker to the next ``win.flip()`` so the timestamp is
  locked to stimulus onset, and lets task metadata be merged into it until then,
* accumulates response metadata until the event ends, and sends ``mod``
  markers for metadata that arrives after the relevant marker was sent,
* closes any still-open events (``{"aborted": true}``) when Python exits.
"""
from __future__ import annotations

import atexit
import math
import time
import warnings
from typing import Optional

from .protocol import (
    EventFlag,
    EventMarker,
    encode_marker,
    make_stream_info,
    new_uuid,
)

try:  # PsychoPy is optional so the runtime can be tested on its own
    from psychopy import logging as _plog
except Exception:  # pragma: no cover
    _plog = None

DEFAULT_STREAM_NAME = "PsychoPyEvents"
DEFAULT_SOURCE_ID = "psychopy_lsl_events"

PENDING, OPEN, ENDED = "pending", "open", "ended"


def _warn(msg: str):
    if _plog is not None:
        _plog.warning(f"psychopy-lsl-events: {msg}")
    else:
        warnings.warn(msg, stacklevel=3)


def _log(msg: str):
    if _plog is not None:
        _plog.data(f"LSL event: {msg}")


def jsonable(value):
    """Convert PsychoPy/numpy values into something json.dumps accepts (NaN/inf -> None)."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(v) for v in value]
    if hasattr(value, "tolist"):  # numpy scalars and arrays
        return jsonable(value.tolist())
    return str(value)


class ActiveEvent:
    """Handle for one occurrence of an event (one UUID)."""

    def __init__(self, name: str, event_class: str, uuid: str, parent_uuid: Optional[str], task: dict):
        self.name = name
        self.event_class = event_class
        self.uuid = uuid
        self.parent_uuid = parent_uuid
        self.task = task
        self.response: dict = {}
        self.state = PENDING
        self.onset: Optional[float] = None
        self.offset: Optional[float] = None

    @property
    def is_open(self) -> bool:
        return self.state != ENDED

    def __repr__(self):
        return (f"<ActiveEvent {self.name!r} class={self.event_class!r} "
                f"uuid={self.uuid} state={self.state}>")


class EventManager:
    def __init__(self, stream_name: str = DEFAULT_STREAM_NAME, source_id: str = DEFAULT_SOURCE_ID,
                 compress="auto", outlet=None, clock=None, flush_wait: float = 0.5):
        self.stream_name = stream_name
        self.source_id = source_id
        self.compress = compress
        self.flush_wait = flush_wait
        self._outlet = outlet
        self._clock = clock
        self._stack: list[ActiveEvent] = []
        self._by_name: dict[str, ActiveEvent] = {}
        self._by_uuid: dict[str, ActiveEvent] = {}
        self.n_pushed = 0

    # --- stream ---------------------------------------------------------
    @property
    def outlet(self):
        if self._outlet is None:
            import pylsl

            self._outlet = pylsl.StreamOutlet(make_stream_info(self.stream_name, self.source_id))
        return self._outlet

    def now(self) -> float:
        if self._clock is None:
            import pylsl

            self._clock = pylsl.local_clock
        return self._clock()

    def configure(self, stream_name: Optional[str] = None, source_id: Optional[str] = None,
                  wait_for_consumers: float = 0.0):
        """Set stream properties and create the outlet now (so recorders can find it early)."""
        for attr, value in (("stream_name", stream_name), ("source_id", source_id)):
            if not value or value == getattr(self, attr):
                continue
            if self._outlet is not None:
                _warn(f"outlet already created with {attr}={getattr(self, attr)!r}; ignoring {value!r}")
            else:
                setattr(self, attr, value)
        outlet = self.outlet
        if wait_for_consumers and wait_for_consumers > 0 and hasattr(outlet, "wait_for_consumers"):
            if not outlet.have_consumers():
                if not outlet.wait_for_consumers(float(wait_for_consumers)):
                    _warn(f"no LSL consumer connected to {self.stream_name!r} "
                          f"after {wait_for_consumers}s; continuing anyway")
        return self

    def _push(self, ev: ActiveEvent, flag: EventFlag, task=None, response=None,
              timestamp: Optional[float] = None) -> float:
        marker = EventMarker(
            ev.event_class, ev.uuid, flag,
            task=jsonable(task or {}), response=jsonable(response or {}),
            parent_uuid=ev.parent_uuid if flag is EventFlag.START else None,
        )
        ts = self.now() if timestamp is None else timestamp
        self.outlet.push_sample([encode_marker(marker, self.compress)], ts)
        self.n_pushed += 1
        _log(f"{flag.value} {ev.event_class} ({ev.name}) {ev.uuid}")
        return ts

    # --- events ---------------------------------------------------------
    def resolve(self, target=None) -> Optional[ActiveEvent]:
        """Find an event: None -> innermost open event; or an ActiveEvent, Builder name or UUID."""
        if target is None or target == "":
            return self._stack[-1] if self._stack else None
        if isinstance(target, ActiveEvent):
            return target
        target = str(target)
        for ev in reversed(self._stack):
            if ev.name == target:
                return ev
        return self._by_name.get(target) or self._by_uuid.get(target)

    def start(self, name: str, event_class: Optional[str] = None, task: Optional[dict] = None,
              win=None) -> ActiveEvent:
        """Open a new event (new UUID). With ``win`` the start marker is sent on the next flip."""
        # A Builder event can't contain itself, so an open event with this name was never
        # closed (e.g. its end was skipped); close it so the stack/parents stay consistent.
        for stale in [ev for ev in self._stack if ev.name == name]:
            _warn(f"event {name!r} ({stale.uuid}) was still open; closing it")
            self.end(stale, {"auto_closed": True})
        parent = self._stack[-1].uuid if self._stack else None
        ev = ActiveEvent(name, event_class or name, new_uuid(), parent, dict(task or {}))
        self._stack.append(ev)
        self._by_name[name] = ev
        self._by_uuid[ev.uuid] = ev
        if win is not None and hasattr(win, "callOnFlip"):
            win.callOnFlip(self._flush_start, ev)
        else:
            self._flush_start(ev)
        return ev

    def _flush_start(self, ev: ActiveEvent):
        if ev.state != PENDING:
            return
        ev.onset = self._push(ev, EventFlag.START, task=ev.task)
        ev.state = OPEN

    def end(self, target=None, response: Optional[dict] = None) -> Optional[ActiveEvent]:
        """Close an event, sending its accumulated response metadata on the end marker."""
        ev = self.resolve(target)
        if ev is None:
            _warn(f"end(): no open event matching {target!r}")
            return None
        if ev.state == ENDED:
            _warn(f"end(): event {ev.name!r} ({ev.uuid}) already ended")
            return ev
        self._flush_start(ev)
        if response:
            ev.response.update(response)
        ev.offset = self._push(ev, EventFlag.END, response=ev.response)
        ev.state = ENDED
        if ev in self._stack:
            self._stack.remove(ev)
        return ev

    def add_metadata(self, section: str, data: dict, target=None, deliver: str = "merge"):
        """Attach ``task`` or ``response`` metadata to an event.

        deliver="merge": task metadata is merged into a start marker that has not been
        sent yet, response metadata into the (future) end marker; if that marker was
        already sent, a ``mod`` marker is sent instead. deliver="modifier": always send
        a ``mod`` marker now.
        """
        if section not in ("task", "response"):
            raise ValueError(f"section must be 'task' or 'response', not {section!r}")
        if deliver not in ("merge", "modifier"):
            raise ValueError(f"deliver must be 'merge' or 'modifier', not {deliver!r}")
        ev = self.resolve(target)
        if ev is None:
            _warn(f"no event matching {target or '(innermost)'!r}; {section} metadata not sent")
            return None
        data = dict(data or {})
        if section == "task":
            if deliver == "merge" and ev.state == PENDING:
                ev.task.update(data)
                return ev
            ev.task.update(data)
            if ev.state == PENDING:
                self._flush_start(ev)
            self._push(ev, EventFlag.MODIFY, task=data)
        else:
            if deliver == "merge" and ev.state != ENDED:
                ev.response.update(data)
                return ev
            ev.response.update(data)
            if ev.state == PENDING:
                self._flush_start(ev)
            self._push(ev, EventFlag.MODIFY, response=data)
        return ev

    def modify(self, target=None, task: Optional[dict] = None, response: Optional[dict] = None):
        """Send a ``mod`` marker immediately."""
        ev = self.resolve(target)
        if ev is None:
            _warn(f"modify(): no event matching {target!r}")
            return None
        self._flush_start(ev)
        ev.task.update(task or {})
        ev.response.update(response or {})
        self._push(ev, EventFlag.MODIFY, task=task, response=response)
        return ev

    @property
    def open_events(self) -> list:
        return list(self._stack)

    def close_all(self, response: Optional[dict] = None):
        for ev in reversed(list(self._stack)):
            self.end(ev, response)

    def shutdown(self):
        """Close open events as aborted and give consumers a moment to receive the last markers."""
        if self._stack:
            self.close_all({"aborted": True})
        if self._outlet is not None and self.n_pushed and self.flush_wait > 0:
            try:
                if self._outlet.have_consumers():
                    time.sleep(self.flush_wait)
            except Exception:
                pass


# --- module-level singleton used by compiled experiments --------------------
_manager: Optional[EventManager] = None


def manager() -> EventManager:
    global _manager
    if _manager is None:
        _manager = EventManager()
        atexit.register(_shutdown)
    return _manager


def _shutdown():
    if _manager is not None:
        _manager.shutdown()


def configure(stream_name=None, source_id=None, wait_for_consumers=0.0) -> EventManager:
    return manager().configure(stream_name, source_id, wait_for_consumers)


def start(name, event_class=None, task=None, win=None) -> ActiveEvent:
    return manager().start(name, event_class, task, win)


def end(target=None, response=None):
    return manager().end(target, response)


def add_metadata(section, data, target=None, deliver="merge"):
    return manager().add_metadata(section, data, target, deliver)


def add_task(data, target=None, deliver="merge"):
    return manager().add_metadata("task", data, target, deliver)


def add_response(data, target=None, deliver="merge"):
    return manager().add_metadata("response", data, target, deliver)


def modify(target=None, task=None, response=None):
    return manager().modify(target, task, response)


def get(target=None) -> Optional[ActiveEvent]:
    return manager().resolve(target)
