"""Builder Component that attaches task/response metadata to an enclosing LSL event."""
from __future__ import annotations

from pathlib import Path

from psychopy.experiment.components import BaseComponent, Param
from psychopy.localization import _translate

from ._utils import IMPORT_KW, dictParamToCode

_TIMING_PARAMS = ("startType", "startVal", "startEstim", "stopType", "stopVal",
                  "durationEstim", "saveStartStop", "syncScreenRefresh")


class LSLEventMetadataComponent(BaseComponent):
    """Sends task or response metadata for an LSL event."""

    categories = ["Custom", "Responses"]
    targets = ["PsychoPy"]
    plugin = "psychopy-lsl-events"
    iconSVG = Path(__file__).parent / "LSLEventMetadata.svg"
    tooltip = _translate("LSL event metadata: attach task or response metadata to the "
                         "enclosing LSL event")

    def __init__(self, exp, parentName, name="lslMetadata", targetEvent="", section="response",
                 deliver="merge", metadata=None, when="routine end"):
        super().__init__(exp, parentName, name=name)
        for key in _TIMING_PARAMS:
            self.params.pop(key, None)
        self.order = ["name", "section", "metadata", "when", "targetEvent", "deliver"]

        self.params["section"] = Param(
            section, valType="str", inputType="choice", categ="Basic",
            allowedVals=["task", "response"],
            allowedLabels=[_translate("Task metadata"), _translate("Response metadata")],
            label=_translate("Metadata type"),
            hint=_translate("Task metadata describes the event (condition, expected answer...); "
                            "response metadata describes the subject's behaviour (RT, accuracy...)."))
        self.params["metadata"] = Param(
            metadata or {}, valType="dict", inputType="dict", categ="Basic",
            allowedLabels=(_translate("Field"), _translate("Value")),
            label=_translate("Metadata"),
            hint=_translate("Values are Python expressions, e.g. key_resp.rt, key_resp.corr, "
                            "congruent, or 'left' (quoted for literal text)."))
        self.params["when"] = Param(
            when, valType="str", inputType="choice", categ="Basic",
            allowedVals=["routine start", "routine end"],
            allowedLabels=[_translate("Routine start"), _translate("Routine end")],
            label=_translate("Send at"),
            hint=_translate("Evaluate and send the metadata at the start or the end of this "
                            "Routine."))
        self.params["targetEvent"] = Param(
            targetEvent, valType="str", inputType="single", categ="Basic",
            label=_translate("Target event"),
            hint=_translate("Name of the LSL event to attach to. Blank = the innermost LSL event "
                            "enclosing this Routine. A name of an event that has already ended "
                            "(e.g. the previous block) sends a modifier for it."))
        self.params["deliver"] = Param(
            deliver, valType="str", inputType="choice", categ="Basic",
            allowedVals=["merge", "modifier"],
            allowedLabels=[_translate("With start/end marker if possible"),
                           _translate("Immediately, as a modifier")],
            label=_translate("Delivery"),
            hint=_translate("Merge task metadata into the event's start marker (if not sent yet) "
                            "and response metadata into its end marker; otherwise a 'mod' "
                            "marker is sent. 'Immediately' always sends a 'mod' marker now."))

        exp.requireImport(**IMPORT_KW)

    def _writeSend(self, buff):
        code = (
            f"# LSL event metadata from {self.params['name'].val}\n"
            f"lslEvents.add_metadata(\n"
            f"    {self.params['section'].val!r},\n"
            f"    {dictParamToCode(self.params['metadata'].val)},\n"
            f"    target={self.params['targetEvent']},\n"
            f"    deliver={self.params['deliver'].val!r},\n"
            f")\n"
        )
        buff.writeIndentedLines(code)

    def writeRoutineStartCode(self, buff):
        if self.params["when"].val == "routine start":
            self._writeSend(buff)

    def writeRoutineEndCode(self, buff):
        if self.params["when"].val == "routine end":
            self._writeSend(buff)
