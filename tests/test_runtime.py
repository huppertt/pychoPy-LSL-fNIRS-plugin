"""Unit tests for the runtime event manager (no PsychoPy or network needed).

    python tests/test_runtime.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from psychopy_lsl_events.protocol import EventCollector, EventFlag, decode_marker  # noqa: E402
from psychopy_lsl_events.runtime import EventManager  # noqa: E402


class FakeOutlet:
    def __init__(self):
        self.samples = []

    def push_sample(self, sample, timestamp):
        self.samples.append((sample[0], timestamp))

    def have_consumers(self):
        return False


class FakeWin:
    def __init__(self):
        self.callbacks = []

    def callOnFlip(self, fn, *args):
        self.callbacks.append((fn, args))

    def flip(self):
        callbacks, self.callbacks = self.callbacks, []
        for fn, args in callbacks:
            fn(*args)


class Clock:
    t = 0.0

    def __call__(self):
        self.t += 1.0
        return self.t


def make():
    outlet = FakeOutlet()
    return EventManager(outlet=outlet, clock=Clock()), outlet


def decoded(outlet):
    return [decode_marker(p) for p, _ in outlet.samples]


def test_parent_and_sync_to_flip():
    mgr, outlet = make()
    win = FakeWin()
    block = mgr.start("block", "FlankerBlock", {"block": 0}, win=win)
    trial = mgr.start("trial", "FlankerTrial", {"congruent": True}, win=win)
    mgr.add_metadata("task", {"expected": "left"})  # merges into the pending trial start
    assert outlet.samples == []
    win.flip()
    m = decoded(outlet)
    assert [x.event_class for x in m] == ["FlankerBlock", "FlankerTrial"]
    assert m[1].parent_uuid == block.uuid and m[0].parent_uuid is None
    assert m[1].task == {"congruent": True, "expected": "left"}

    mgr.add_metadata("response", {"rt": 0.4, "correct": True})
    mgr.end(trial)
    mgr.end(block)
    end = decoded(outlet)[2]
    assert end.flag is EventFlag.END and end.response == {"rt": 0.4, "correct": True}

    # metadata for an ended event (by name) becomes a modifier
    mgr.add_metadata("response", {"mean_rt": 0.4}, target="block")
    mod = decoded(outlet)[-1]
    assert mod.flag is EventFlag.MODIFY and mod.event_uuid == block.uuid
    assert mod.response == {"mean_rt": 0.4}


def test_task_after_start_and_explicit_modifier():
    mgr, outlet = make()
    ev = mgr.start("trial", "T")
    mgr.add_metadata("task", {"difficulty": 2})  # start already sent -> mod with task
    mgr.add_metadata("response", {"x": 1}, deliver="modifier")
    mgr.end(ev)
    flags = [(m.flag.value, m.task, m.response) for m in decoded(outlet)]
    assert flags == [("start", {}, {}), ("mod", {"difficulty": 2}, {}),
                     ("mod", {}, {"x": 1}), ("end", {}, {"x": 1})]


def test_end_flushes_pending_start_and_values_are_json_safe():
    mgr, outlet = make()
    ev = mgr.start("e", win=FakeWin())  # flip never happens
    mgr.end(ev, {"rt": float("nan"), "keys": ("left",)})
    m = decoded(outlet)
    assert [x.flag.value for x in m] == ["start", "end"]
    assert m[1].response == {"rt": None, "keys": ["left"]}


def test_stale_event_auto_closed_and_shutdown_aborts():
    mgr, outlet = make()
    first = mgr.start("trial")
    second = mgr.start("trial")  # previous "trial" was never ended
    assert first.state == "ended" and second.parent_uuid is None
    outer = mgr.start("block")
    mgr.shutdown()
    m = decoded(outlet)
    assert m[1].flag is EventFlag.END and m[1].response == {"auto_closed": True}
    assert {x.event_uuid for x in m[-2:]} == {second.uuid, outer.uuid}
    assert all(x.response == {"aborted": True} for x in m[-2:])
    assert mgr.open_events == []

    col = EventCollector()
    for payload, ts in outlet.samples:
        col.add(payload, ts)
    assert not col.unparsed and all(r.duration is not None for r in col.records())


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
