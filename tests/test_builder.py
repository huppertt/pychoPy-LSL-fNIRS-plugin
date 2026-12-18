"""Builder integration test: load the example .psyexp, compile to Python and JS, and check
the generated code. Run with PsychoPy Studio's Python (PsychoPy + this plugin installed)::

    python tests/test_builder.py
"""
from __future__ import annotations

import ast
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / "examples"))

import build_flanker_example  # noqa: E402  (activates plugins)
from psychopy.experiment import Experiment  # noqa: E402
from psychopy.experiment.loops import getAllLoopTypes  # noqa: E402


def compile_example(folder: Path, **kw):
    path = build_flanker_example.build(folder, **kw)
    exp = Experiment()
    exp.loadFromXML(str(path))
    py = exp.writeScript(str(path), target="PsychoPy", modular=True)
    js = exp.writeScript(str(path), target="PsychoJS", modular=True)
    return exp, path, py, js


def check_python(py: str):
    ast.parse(py)
    assert "from psychopy_lsl_events import runtime as lslEvents" in py
    assert "lslEvents.configure(stream_name='PsychoPyEvents'" in py
    assert py.count("lslEvents.configure(") == 1
    for name in ("restBlock", "flankerBlock", "flankerTrial"):
        assert f"{name} = lslEvents.start(" in py, name
        assert f"lslEvents.end({name})" in py, name
    assert "task={'congruency': congruency, 'expected': corrAns, 'stimulus': stimulus}" in py
    assert "{'rt': key_resp.rt, 'response': key_resp.keys, 'correct': key_resp.corr}" in py
    assert "target='flankerBlock'" in py

    lines = py.splitlines()

    def indent_of(snippet):
        line = next(ln for ln in lines if snippet in ln)
        return len(line) - len(line.lstrip())

    # events sit inside the right loop bodies and don't add indentation themselves
    assert indent_of("flankerTrial = lslEvents.start(") == indent_of("for thisTrial in trials:") + 4
    assert indent_of("lslEvents.end(flankerTrial)") == indent_of("flankerTrial = lslEvents.start(")
    assert indent_of("restBlock = lslEvents.start(") == indent_of("for thisBlock in blocks:") + 4
    assert indent_of("lslEvents.end(flankerBlock)") == indent_of("flankerBlock = lslEvents.start(")

    # LSL events must be transparent: routines inside `trials` still belong to `trials`
    assert "currentLoop = flankerTrial" not in py
    assert "thisExp.addLoop(flankerTrial)" not in py
    start = py.index("flankerTrial = lslEvents.start(")
    stop = py.index("lslEvents.end(flankerTrial)")
    trialBody = py[start:stop]
    assert "trials.addData(" in trialBody or "thisTrial" in trialBody
    assert "thisExp.nextEntry()" in py[stop:py.index("lslEvents.end(flankerBlock)")] or \
        "trials.finished" in py  # trial rows still end via the trials loop


def check_js(js: str):
    assert "function flankerTrialLoopBegin(flankerTrialLoopScheduler, snapshot)" in js
    assert "flankerTrialLoopScheduler.add(trialRoutineBegin(snapshot));" in js
    assert "const trialsLoopScheduler = new Scheduler(psychoJS);" in js
    assert "flankerBlockLoopScheduler.add(trialsLoopBegin(trialsLoopScheduler, snapshot));" in js
    assert "async function flankerTrialLoopEnd()" in js
    assert "lslEvents" not in js
    node = shutil.which("node")
    if node:
        with tempfile.NamedTemporaryFile("w", suffix=".mjs", delete=False) as f:
            f.write(js)
        res = subprocess.run([node, "--check", f.name], capture_output=True, text=True)
        Path(f.name).unlink()
        assert res.returncode == 0, res.stderr


def check_profiles():
    assert "LSLEventLoop" in getAllLoopTypes()
    from psychopy.experiment import getLoopProfiles, getElementProfiles

    assert getLoopProfiles()["LSLEventLoop"]["label"] == "LSL event"
    comp = getElementProfiles()["LSLEventMetadataComponent"]
    assert "startVal" not in comp["params"] and "metadata" in comp["params"]


def main():
    check_profiles()
    with tempfile.TemporaryDirectory() as tmp:
        exp, path, py, js = compile_example(Path(tmp))
        check_python(py)
        check_js(js)
        # round trip: saving the loaded experiment keeps the event loops and their params
        again = Path(tmp) / "again.psyexp"
        exp.saveToXML(str(again))
        exp2 = Experiment()
        exp2.loadFromXML(str(again))
        loops = {e.loop.name: e.loop for e in exp2.flow if e.getType() == "LoopInitiator"}
        assert type(loops["flankerTrial"]).__name__ == "LSLEventLoop"
        assert "expected" in str(loops["flankerTrial"].params["taskMetadata"].val)
    print("builder tests passed")


if __name__ == "__main__":
    main()
