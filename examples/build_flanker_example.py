"""Build the example Flanker experiment (flanker_lsl_events.psyexp) that uses the plugin.

Run with PsychoPy Studio's Python, e.g.::

    "~/Library/Application Support/psychopy4/.python/2026.2.3/bin/python" build_flanker_example.py

Flow::

    blocks (loop, 2 reps)
    ├─ restBlock (LSL event "Rest")            -> rest (20 s fixation)
    ├─ flankerBlock (LSL event "FlankerBlock")
    │   └─ trials (loop, 4 conditions x 5)
    │       ├─ flankerTrial (LSL event "FlankerTrial", task metadata) -> trial (+ response metadata)
    │       └─ iti
    └─ blockSummary  (sends a modifier for flankerBlock with mean RT / accuracy)
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

from psychopy import plugins

plugins.activatePlugins()

from psychopy.experiment import Experiment  # noqa: E402
from psychopy.experiment.components.code import CodeComponent  # noqa: E402
from psychopy.experiment.components.keyboard import KeyboardComponent  # noqa: E402
from psychopy.experiment.components.text import TextComponent  # noqa: E402
from psychopy.experiment.loops import LoopInitiator, LoopTerminator, TrialHandler  # noqa: E402
from psychopy.experiment.routines import Routine  # noqa: E402

from psychopy_lsl_events.builder import LSLEventLoop, LSLEventMetadataComponent  # noqa: E402

HERE = Path(__file__).parent
CONDITIONS = [
    {"stimulus": "<<<<<", "congruency": "congruent", "corrAns": "left"},
    {"stimulus": ">>>>>", "congruency": "congruent", "corrAns": "right"},
    {"stimulus": ">><>>", "congruency": "incongruent", "corrAns": "left"},
    {"stimulus": "<<><<", "congruency": "incongruent", "corrAns": "right"},
]


def _text(exp, routine, name, text, start=0.0, dur=1.0, height=0.05, everyRepeat=False):
    comp = TextComponent(exp, routine.name, name=name, text=text, startVal=start, stopVal=dur,
                         letterHeight=height)
    if everyRepeat:
        comp.params["text"].updates = "set every repeat"
    routine.addComponent(comp)
    return comp


def build(folder: Path = HERE, name: str = "flanker_lsl_events", restDur=20.0, trialReps=5,
          blockReps=2, fullScreen=True) -> Path:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    condFile = folder / "flanker_conditions.csv"
    with open(condFile, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(CONDITIONS[0]))
        writer.writeheader()
        writer.writerows(CONDITIONS)

    exp = Experiment()
    exp.settings.params["expName"].val = name
    exp.settings.params["Full-screen window"].val = fullScreen
    exp.settings.params["Units"].val = "height"

    # --- routines -------------------------------------------------------
    rest = Routine("rest", exp)
    _text(exp, rest, "fixation", "+", dur=restDur, height=0.1)

    trial = Routine("trial", exp)
    _text(exp, trial, "arrows", "$stimulus", dur=1.5, height=0.1, everyRepeat=True)
    key = KeyboardComponent(exp, "trial", name="key_resp", allowedKeys="'left','right'",
                            storeCorrect=True, correctAns="$corrAns", stopVal=1.5)
    trial.addComponent(key)
    trial.addComponent(CodeComponent(
        exp, "trial", name="collectBlockStats",
        beginExp="blockRTs, blockCorr = [], []",
        endRoutine=("if key_resp.keys:\n"
                    "    blockRTs.append(key_resp.rt)\n"
                    "blockCorr.append(key_resp.corr)"),
        codeType="Py"))
    resp = LSLEventMetadataComponent(
        exp, "trial", name="trialResponse", section="response", when="routine end",
        metadata={"rt": "key_resp.rt", "response": "key_resp.keys", "correct": "key_resp.corr"})
    trial.addComponent(resp)

    iti = Routine("iti", exp)
    _text(exp, iti, "itiFix", "+", dur=0.3, height=0.1)

    summary = Routine("blockSummary", exp)
    summary.addComponent(CodeComponent(
        exp, "blockSummary", name="computeBlockStats",
        beginRoutine=("meanRT = sum(blockRTs) / len(blockRTs) if blockRTs else None\n"
                      "accuracy = sum(blockCorr) / len(blockCorr) if blockCorr else None\n"
                      "blockRTs, blockCorr = [], []"),
        codeType="Py"))
    summary.addComponent(LSLEventMetadataComponent(
        exp, "blockSummary", name="blockStats", section="response", when="routine start",
        targetEvent="flankerBlock",
        metadata={"mean_rt": "meanRT", "accuracy": "accuracy"}))
    _text(exp, summary, "doneText", "Block complete", dur=1.0)

    for r in (rest, trial, iti, summary):
        exp.addRoutine(r.name, r)

    # --- loops and LSL events ---------------------------------------------
    blocks = TrialHandler(exp, name="blocks", nReps=blockReps, loopType="sequential",
                          isTrials=False)
    trials = TrialHandler(exp, name="trials", nReps=trialReps, loopType="random",
                          conditionsFile=condFile.name)
    restBlock = LSLEventLoop(exp, name="restBlock", eventClass="Rest",
                             taskMetadata={"block": "blocks.thisN"})
    # (`trials` is created inside flankerBlock, so its size is given as a number here)
    flankerBlock = LSLEventLoop(exp, name="flankerBlock", eventClass="FlankerBlock",
                                taskMetadata={"block": "blocks.thisN",
                                              "n_trials": str(len(CONDITIONS) * trialReps)})
    flankerTrial = LSLEventLoop(exp, name="flankerTrial", eventClass="FlankerTrial",
                                taskMetadata={"congruency": "congruency", "expected": "corrAns",
                                              "stimulus": "stimulus"})
    for loop in (blocks, trials, restBlock, flankerBlock, flankerTrial):
        exp.namespace.add(loop.name)

    exp.flow.extend([
        LoopInitiator(blocks),
        LoopInitiator(restBlock), rest, LoopTerminator(restBlock),
        LoopInitiator(flankerBlock),
        LoopInitiator(trials),
        LoopInitiator(flankerTrial), trial, LoopTerminator(flankerTrial),
        iti,
        LoopTerminator(trials),
        LoopTerminator(flankerBlock),
        summary,
        LoopTerminator(blocks),
    ])

    path = folder / f"{name}.psyexp"
    exp.saveToXML(str(path))
    return path


if __name__ == "__main__":
    out = build(Path(sys.argv[1]) if len(sys.argv) > 1 else HERE)
    print(f"wrote {out}")
