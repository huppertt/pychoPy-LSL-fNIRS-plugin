"""Builder flow element: an "LSL event" that wraps one or more Routines.

It is implemented as a loop type (so it can be placed on the Flow exactly like a
loop) but it never repeats: it sends a ``start`` marker where it opens and an
``end`` marker where it closes. Every time execution passes through it, a new
UUID is created; the UUID of the innermost enclosing LSL event is sent as
``parent``.
"""
from __future__ import annotations

from psychopy.experiment.loops import _BaseLoopHandler, LoopInitiator
from psychopy.experiment.params import Param
from psychopy.localization import _translate

from ._utils import IMPORT_KW, dictParamToCode


class _TransparentLoopList(list):
    """Flow._loopList that ignores LSL events.

    Builder code generation treats ``flow._loopList[-1]`` as the loop that owns the
    current Routine (for ``thisExp.nextEntry()``, ``currentLoop``, data saving...).
    LSL events must not change that, so they are never pushed onto the list.
    """

    def append(self, item):
        if not isinstance(item, LSLEventLoop):
            super().append(item)

    def remove(self, item):
        if not isinstance(item, LSLEventLoop):
            super().remove(item)


def _makeLoopListTransparent(flow):
    if flow is not None and not isinstance(flow._loopList, _TransparentLoopList):
        flow._loopList = _TransparentLoopList(flow._loopList)


class LSLEventLoop(_BaseLoopHandler):
    """Marks the start and end of an event over LSL (does not repeat)."""

    tag = "LSLEventLoop"  # must equal the class name (used as loopType in .psyexp files)
    label = _translate("LSL event")
    plugin = "psychopy-lsl-events"

    def __init__(self, exp, name="lslEvent", eventClass="", taskMetadata=None,
                 includeConditions=False, syncToFlip=True, saveUUID=True,
                 streamName="PsychoPyEvents", waitForConsumers=0):
        super().__init__()
        self.type = "LSLEventLoop"
        self.exp = exp
        self.order = [
            "name", "eventClass", "taskMetadata", "includeConditions", "syncToFlip", "saveUUID",
            "streamName", "waitForConsumers",
        ]
        self.params = {}
        self.params["name"] = Param(
            name, valType="code", inputType="name", categ=None,
            label=_translate("Name"),
            hint=_translate("Name of this event in the experiment. In code, this name holds the "
                            "running event (e.g. `myEvent.uuid`)."))
        self.params["eventClass"] = Param(
            eventClass, valType="str", inputType="single", categ="Basic",
            label=_translate("Event class"),
            hint=_translate("Class of event sent in the marker (e.g. FlankerTrial). Blank uses the "
                            "name. Start with $ to compute it, e.g. $blockType."))
        self.params["taskMetadata"] = Param(
            taskMetadata or {}, valType="dict", inputType="dict", categ="Basic",
            allowedLabels=(_translate("Field"), _translate("Value")),
            label=_translate("Task metadata"),
            hint=_translate("Metadata sent with the start marker. Values are Python expressions: "
                            "a conditions column (congruent), a literal ('left') or a number."))
        self.params["includeConditions"] = Param(
            includeConditions, valType="bool", inputType="bool", categ="Basic",
            label=_translate("Include loop conditions"),
            hint=_translate("Also send every column of the current conditions row of the "
                            "enclosing loop as task metadata."))
        self.params["syncToFlip"] = Param(
            syncToFlip, valType="bool", inputType="bool", categ="Basic",
            label=_translate("Sync start to screen flip"),
            hint=_translate("Send the start marker on the next screen refresh (the first frame "
                            "of the first Routine) instead of immediately. Task metadata from "
                            "LSL event metadata Components at Routine start is merged into it."))
        self.params["saveUUID"] = Param(
            saveUUID, valType="bool", inputType="bool", categ="Data",
            label=_translate("Save UUID in data file"),
            hint=_translate("Add a column <name>.uuid to the PsychoPy data file."))
        self.params["streamName"] = Param(
            streamName, valType="str", inputType="single", categ="LSL",
            label=_translate("Stream name"),
            hint=_translate("Name of the LSL marker stream. All LSL events share one stream; "
                            "the first one to start sets the name."))
        self.params["waitForConsumers"] = Param(
            waitForConsumers, valType="code", inputType="single", categ="LSL",
            label=_translate("Wait for recorder (s)"),
            hint=_translate("At experiment start, wait up to this many seconds for a recorder "
                            "(e.g. LabRecorder) to connect to the stream. 0 = don't wait."))

        exp.requireImport(**IMPORT_KW)
        _makeLoopListTransparent(getattr(exp, "flow", None))

    @property
    def name(self):
        return self.params["name"].val

    def getType(self):
        return "LSLEventLoop"

    # --- Python ---------------------------------------------------------
    def writeInitCode(self, buff):
        flow = self.exp.flow
        if getattr(flow, "_lslEventsConfigured", False):
            return
        flow._lslEventsConfigured = True
        code = (
            "# create the LSL event marker outlet now so recorders can find it\n"
            "lslEvents.configure(stream_name=%(streamName)s, "
            "wait_for_consumers=%(waitForConsumers)s)\n"
        )
        params = dict(self.params)
        if str(params["waitForConsumers"].val).strip() in ("", "None"):
            params["waitForConsumers"] = 0
        buff.writeIndentedLines(code % params)

    def _enclosingLoopIndex(self):
        """Name of the current-conditions variable of the enclosing trial loop, if any."""
        loops = self.exp.flow._loopList
        if loops and loops[-1].getType() == "TrialHandler":
            return getattr(loops[-1], "thisName", None)
        return None

    def _eventClassCode(self):
        if str(self.params["eventClass"].val).strip():
            return str(self.params["eventClass"])
        return repr(self.name)

    def writeLoopStartCode(self, buff):
        _makeLoopListTransparent(self.exp.flow)
        extra = ""
        if self.params["includeConditions"].val:
            loopIndex = self._enclosingLoopIndex()
            if loopIndex:
                extra = f"(dict({loopIndex}) if {loopIndex} else {{}})"
        code = (
            f"\n# --- Start LSL event \"{self.name}\" ---\n"
            f"{self.name} = lslEvents.start(\n"
            f"    {self.name!r},\n"
            f"    event_class={self._eventClassCode()},\n"
            f"    task={dictParamToCode(self.params['taskMetadata'].val, extra)},\n"
            f"    win={'win' if self.params['syncToFlip'].val else 'None'},\n"
            f")\n"
        )
        if self.params["saveUUID"].val:
            code += f"thisExp.addData('{self.name}.uuid', {self.name}.uuid)\n"
        buff.writeIndentedLines(code)

    def writeLoopEndCode(self, buff):
        buff.writeIndentedLines(
            f"# --- End LSL event \"{self.name}\" ---\n"
            f"lslEvents.end({self.name})\n"
        )

    # --- JS: LSL is not available in the browser, so just run the children ---
    def writeLoopStartCodeJS(self, buff, modular):
        _makeLoopListTransparent(self.exp.flow)
        name = self.name
        lines = [
            f"\nfunction {name}LoopBegin({name}LoopScheduler, snapshot) {{",
            "  return async function() {",
            f"    // LSL event \"{name}\": LSL markers are not sent online (PsychoJS)",
        ]
        for child in self.exp.flow.loopDict.get(self, []):
            childName = child.params["name"].val
            if isinstance(child, (LoopInitiator, _BaseLoopHandler)):
                lines += [
                    f"    const {childName}LoopScheduler = new Scheduler(psychoJS);",
                    f"    {name}LoopScheduler.add({childName}LoopBegin({childName}LoopScheduler, snapshot));",
                    f"    {name}LoopScheduler.add({childName}LoopScheduler);",
                    f"    {name}LoopScheduler.add({childName}LoopEnd);",
                ]
            else:
                lines += [
                    f"    {name}LoopScheduler.add({childName}RoutineBegin(snapshot));",
                    f"    {name}LoopScheduler.add({childName}RoutineEachFrame());",
                    f"    {name}LoopScheduler.add({childName}RoutineEnd(snapshot));",
                ]
        lines += [
            "    return Scheduler.Event.NEXT;",
            "  }",
            "}",
        ]
        buff.writeIndentedLines("\n".join(lines) + "\n")

    def writeLoopEndCodeJS(self, buff):
        buff.writeIndentedLines(
            f"\nasync function {self.name}LoopEnd() {{\n"
            "  return Scheduler.Event.NEXT;\n"
            "}\n"
        )

    def writeLoopEndIterationCodeJS(self, buff):
        pass
