"""JSON event-marker protocol for LSL (``lsl-json-events`` v1).

Each LSL sample is one string on a single-channel, irregular-rate ``cf_string``
stream. The string is a compact JSON object::

    {"v": 1, "class": "FlankerTrial", "uuid": "<32 hex>", "flag": "start",
     "parent": "<32 hex>", "task": {...}, "resp": {...}}

* ``flag`` is ``start`` | ``end`` | ``mod``. ``start``/``end`` carry timing (the
  LSL timestamp of the sample); ``mod`` only updates metadata of an event.
* ``task`` metadata may be sent on ``start`` or ``mod``; ``resp`` metadata on
  ``end`` or ``mod``.
* Large payloads are zlib-compressed and base64-encoded, prefixed with ``Z:``.

This module has no PsychoPy dependency, so it can be used by analysis code too.
"""
from __future__ import annotations

import base64
import binascii
import json
import uuid
import zlib
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

PROTOCOL_NAME = "lsl-json-events"
PROTOCOL_VERSION = 1
COMPRESSED_PREFIX = "Z:"


class EventFlag(str, Enum):
    START = "start"
    END = "end"
    MODIFY = "mod"


def _normalize_uuid(value) -> str:
    """Validate a UUID (str or uuid.UUID) and return its 32-char hex form."""
    return uuid.UUID(str(value)).hex


def new_uuid() -> str:
    return uuid.uuid4().hex


@dataclass
class EventMarker:
    event_class: str
    event_uuid: str
    flag: EventFlag
    task: dict = field(default_factory=dict)
    response: dict = field(default_factory=dict)
    parent_uuid: Optional[str] = None

    def __post_init__(self):
        if not isinstance(self.event_class, str) or not self.event_class:
            raise ValueError("event_class must be a non-empty string")
        self.flag = EventFlag(self.flag)
        self.event_uuid = _normalize_uuid(self.event_uuid)
        if self.parent_uuid is not None:
            self.parent_uuid = _normalize_uuid(self.parent_uuid)
        if self.flag is EventFlag.START and self.response:
            raise ValueError("response metadata is only allowed on 'end' or 'mod' markers")
        if self.flag is EventFlag.END and self.task:
            raise ValueError("task metadata is only allowed on 'start' or 'mod' markers")


def encode_marker(marker: EventMarker, compress="auto", threshold: int = 256) -> str:
    """Serialize an EventMarker to a compact JSON string for an LSL cf_string channel.

    compress: False = plain JSON, True = always zlib+base64,
              "auto" = compress only if the JSON exceeds `threshold` bytes and compression is smaller.
    """
    msg: dict[str, Any] = {
        "v": PROTOCOL_VERSION,
        "class": marker.event_class,
        "uuid": marker.event_uuid,
        "flag": marker.flag.value,
    }
    if marker.parent_uuid:
        msg["parent"] = marker.parent_uuid
    if marker.task:
        msg["task"] = marker.task
    if marker.response:
        msg["resp"] = marker.response

    # allow_nan=False: NaN/Inf are not valid JSON; use None (null) for missing values.
    text = json.dumps(msg, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    raw = text.encode("utf-8")
    if compress is True or (compress == "auto" and len(raw) > threshold):
        packed = COMPRESSED_PREFIX + base64.b64encode(zlib.compress(raw, 9)).decode("ascii")
        if compress is True or len(packed) < len(raw):
            return packed
    return text


def decode_marker(payload) -> EventMarker:
    """Parse a marker string (plain or compressed JSON). Raises ValueError if it is not a valid message."""
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8")
    if payload.startswith(COMPRESSED_PREFIX):
        try:
            payload = zlib.decompress(
                base64.b64decode(payload[len(COMPRESSED_PREFIX):], validate=True)
            ).decode("utf-8")
        except (binascii.Error, zlib.error) as e:
            raise ValueError(f"corrupt compressed marker: {e}") from e
    msg = json.loads(payload)  # JSONDecodeError is a ValueError
    if not isinstance(msg, dict):
        raise ValueError("marker is not a JSON object")
    if msg.get("v") != PROTOCOL_VERSION:
        raise ValueError(f"unsupported protocol version: {msg.get('v')!r}")
    try:
        return EventMarker(
            event_class=msg["class"],
            event_uuid=msg["uuid"],
            flag=msg["flag"],
            task=msg.get("task") or {},
            response=msg.get("resp") or {},
            parent_uuid=msg.get("parent"),
        )
    except KeyError as e:
        raise ValueError(f"missing required field {e}") from e


def make_stream_info(name: str = "PsychoPyEvents", source_id: str = "psychopy_lsl_events"):
    """Marker StreamInfo with protocol metadata in <desc> so receivers know how to decode it."""
    import pylsl

    info = pylsl.StreamInfo(name, "Markers", 1, pylsl.IRREGULAR_RATE, pylsl.cf_string, source_id)
    desc = info.desc()
    desc.append_child_value("protocol", PROTOCOL_NAME)
    desc.append_child_value("protocol_version", str(PROTOCOL_VERSION))
    desc.append_child_value("encoding", f"json; zlib+base64 when prefixed with '{COMPRESSED_PREFIX}'")
    return info


@dataclass
class EventRecord:
    event_class: str
    event_uuid: str
    parent_uuid: Optional[str] = None
    onset: Optional[float] = None
    offset: Optional[float] = None
    task: dict = field(default_factory=dict)
    response: dict = field(default_factory=dict)
    modified_at: list = field(default_factory=list)

    @property
    def duration(self) -> Optional[float]:
        if self.onset is None or self.offset is None:
            return None
        return self.offset - self.onset


class EventCollector:
    """Rebuilds events (onset/offset/metadata) from a sequence of (payload, timestamp) markers."""

    def __init__(self):
        self.events: dict[str, EventRecord] = {}
        self.unparsed: list = []  # (timestamp, payload, error)

    def add(self, payload, timestamp: float) -> Optional[EventMarker]:
        try:
            m = decode_marker(payload)
        except ValueError as e:
            self.unparsed.append((timestamp, payload, str(e)))
            return None
        rec = self.events.setdefault(m.event_uuid, EventRecord(m.event_class, m.event_uuid))
        if m.flag is EventFlag.START:
            rec.onset, rec.parent_uuid = timestamp, m.parent_uuid
        elif m.flag is EventFlag.END:
            rec.offset = timestamp
        else:
            rec.modified_at.append(timestamp)
        rec.task.update(m.task)
        rec.response.update(m.response)
        return m

    def records(self, event_class: Optional[str] = None, parent_uuid: Optional[str] = None) -> list:
        recs = [r for r in self.events.values()
                if (event_class is None or r.event_class == event_class)
                and (parent_uuid is None or r.parent_uuid == parent_uuid)]
        return sorted(recs, key=lambda r: (r.onset is None, r.onset or 0.0))
