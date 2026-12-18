# psychopy-lsl-events

This program is designed as a Plugin that goes into the existing PsychoPy tools for presenting cognitive tasks.  This plugin adds specific fuctionality to use Lab Streaming Layer (LSL) to mark blocks of events.  Unlike current LSL functionality which marks event triggers (single time-points to denote the start or stop of events), this code uses a more complex JSON-string messaging to send information about the event and additional metadata (reaction time, accuracy, etc).  The code gives each event a unique UUID, which allows us to link events together in order to send a "Start block", "End Block", and "Add Block Metadata" type messages linked by this UUID.  In this way, blocks now have both onset and duration information with the ability to retrospectively add metadata to the block (e.g. delay the reaction time calculation until the subject has actually responded).

The plugin is designed to show up as a toolset inside PsychoPy (see install information below).  Event blocks are assigned by wrapping a section of code in a event-loop.  Because this code sits ontop of PsychoPy without modifying it, the code actually reuses the concept of "loops".  Normally these wrap segments of code to create repreated trials.  Event-loops use the same structure in the code, but are used to mark starts and ends of stimulus marking events.  These can be nested just like "for-loops" in the code and they can be embedded as part of other recursive looks to mark trials.  For example, you can have a structure like this:

            --------            LSL Mark for block 1        ----------                ---- LSL Block 2--
           |                                                          |            | 
           |  --LSL Mark Event 1--          --LSL Mark Event 2--      |            | 
           | |                    |         |                   |     |            | 
    REST - |-|    Event 1         | - ISI - |   Event 2         | ... |. - REST -- | ...

  Where the marks will be a box car around each block and a second type of mark will be around each event.  Metadata (e.g. name, custom strings, congruent/incongruent, reationtime, correct/incorrect RES, etcP) can be added to each event.  Block summary information (e.g. accuracy over the block, average reaction time, etc) can also be linked to the block

  This plugin will send this information over LSL as a formated JSON messaged.  However, this messaging system may not be directly interpreted by your instrument (e.g. the NIRx Aurora software won't know what to do with this).  This tool is part of a suite of methods (including wrappers for Aurora) that I am working on to streamline stimulus event marking for fNIRS research.

  Disclaimer- This is being developed with fNIRS in mind.  Because fNIRS is a hemodynamic, timing errors of a few hundred milliseconds are generally fine.  This code has not been thoroghly tested for its latency to the level that would be needed for (e.g) ERP analysis for EEG. 



```

## Install

Clone the repository:

```bash
git clone https://github.com/huppertt/pychoPy-LSL-fNIRS-plugin.git psychopy-lsl-events
```

You can install into the Python environment used by **PsychoPy Studio**:

```bash
VENV=~/Library/Application\ Support/psychopy4/.python/2026.2.3      # adjust version
~/Library/Application\ Support/psychopy4/.uv/uv pip install -e /path/to/psychopy-lsl-events --python "$VENV/bin/python"
```

For a classic PsychoPy or a standalone environment, use `pip install -e /path/to/psychopy-lsl-events`.

Restart PsychoPy afterwards. The plugin registers itself through the `psychopy.experiment.loops`
and `psychopy.experiment.components` entry points, and it depends on `pylsl`.

## Using it in Builder

### LSL event (flow element)

Insert it like a loop: open *Add Loop* in the flow, choose **New LSL event...**, then click the start and end
points in the flow. It sits transparently inside real loops: routines, components and data
saving still see the enclosing `TrialHandler` as the current loop.

| Parameter | Meaning |
|---|---|
| Name | Name in the experiment. In code this variable holds the active event (`.uuid`, `.task`, ...). |
| Event class | `class` field of the marker, e.g. `FlankerTrial`. If blank, the name is used. |
| Task metadata | Key/value pairs sent with the `start` marker. **Values are Python expressions.** Use `'left'` (with quotes) for a string. Use `corrAns` or `blocks.thisN` for variables. |
| Include loop conditions | Also send every column of the enclosing loop's current conditions row. |
| Sync start to screen flip | Send `start` on the first screen flip of the first routine (default on), so the marker matches stimulus onset. |
| Save UUID in data file | Adds a `<name>.uuid` column to the PsychoPy CSV, so behavioural data can be joined with the LSL markers. |
| Stream name (*LSL* tab) | Name of the marker stream (default `PsychoPyEvents`). All events share one stream, and the first event's setting wins. |
| Wait for recorder (s) (*LSL* tab) | At experiment start, wait up to this many seconds for a consumer such as LabRecorder to connect. |

### LSL event metadata (component)

Put it on a routine that is inside an LSL event.

| Parameter | Meaning |
|---|---|
| Metadata type | `task` (condition, expected answer, ...) or `response` (rt, response, correct, ...). |
| Metadata | Key/value pairs whose values are Python expressions, e.g. `rt: key_resp.rt`, `correct: key_resp.corr`. |
| Send at | Evaluate the expressions at routine start or at routine end (default end). |
| Target event | Blank means the innermost open LSL event. Otherwise give the name of an LSL event; this also works after that event has ended, e.g. a block summary. |
| Delivery | *With start/end marker if possible* (**merge**): task data joins the event's `start` marker if it has not been sent yet, and response data joins the `end` marker; otherwise a `mod` marker is sent. *Immediately, as a modifier*: always sends a `mod` marker now. |

To get a post-hoc block summary, add a routine after the block. Add a Code component that computes
the statistics, then a metadata component with **Target event** = `flankerBlock` and type `response`.
Because the block has already ended, the component sends a `mod` marker with the block's UUID.

### From code components

The generated script imports `from psychopy_lsl_events import runtime as lslEvents`, so Code components can call:

```python
lslEvents.add_response({'confidence': slider.rating})                    # innermost event
lslEvents.add_task({'difficulty': 3}, target='flankerTrial')
lslEvents.modify('flankerBlock', response={'mean_rt': meanRT})           # always a 'mod'
ev = lslEvents.get('flankerTrial'); ev.uuid
```

## Message format (`lsl-json-events`, version 1)

Each event is a sample on an irregular-rate, single-channel `string` stream with type `Markers`. The
stream `desc` contains `protocol`, `protocol_version` and `encoding`. Each sample is compact JSON:

| key | required | description |
|---|---|---|
| `v` | yes | protocol version (`1`) |
| `class` | yes | event class, e.g. `FlankerTrial` |
| `uuid` | yes | 32-hex-digit ID of this event instance; matches start/end/mod |
| `flag` | yes | `start`, `end`, or `mod` (metadata update, with no timing meaning) |
| `parent` | no | UUID of the enclosing event |
| `task` | start/mod | task metadata |
| `resp` | end/mod | response metadata |

The LSL timestamp is the event time. Payloads larger than 256 bytes are sent as `Z:` + base64(zlib(json))
when that makes them smaller. Use `psychopy_lsl_events.decode_marker()` or `EventCollector` on the
receiving side. Values are made JSON-safe: NaN and inf become `null`, numpy types become native types, and unknown objects become `str`.

Special cases:
- `{"auto_closed": true}` in `resp`: the event was still open when it started again.
- `{"aborted": true}` in `resp`: the event was still open when the experiment quit.

## Live event viewer

`psychopy_lsl_events.viewer` is a small Qt app. It records an `lsl-json-events` stream and shows it in real time:

- **Timeline (top):** one lane per event class, with nested classes (e.g. trials) below their parents.
  - An event's bar appears at its `start` marker and grows until the `end` marker arrives. Open events are translucent with a dashed outline.
  - `mod` markers show as ▼. If an event's start was sent before the viewer connected, its bar is hatched.
  - Plain or unparsed markers appear as vertical lines in a **Raw markers** lane. Hover over a line to see its payload.
  - The red line is "now". Hover over a bar to see its metadata, and click it to select the event in the table.
- **Events table:** event (indented by nesting level), onset, and duration, which is filled in when the event ends ("…" while it is open). It also shows task metadata, response metadata, the parent UUID and the event UUID.
- **Raw markers tab:** every received payload, including ones that are not `lsl-json-events` markers.
- **Save CSV…:** exports one row per event (relative and LSL onset/offset, duration, depth, and the task/response as JSON).

```bash
"$VENV/bin/lsl-events-viewer"              # auto-connects to 'PsychoPyEvents' when it appears
"$VENV/bin/lsl-events-viewer" --demo       # simulated Flanker stream, no PsychoPy needed
"$VENV/bin/python" -m psychopy_lsl_events.viewer --stream MyMarkers --window 0   # whole session
```

It needs PyQt6 (bundled with PsychoPy) or PySide6. In other environments use `pip install -e ".[viewer]"`.
Times are in seconds from when the viewer connected (or was last cleared). The LSL clock offset to the sender is corrected
(`proc_clocksync`). The viewer can run alongside LabRecorder, and it re-attaches automatically when the
experiment is restarted, because the stream keeps the same source ID.

### iPhone BLE bridge (macOS and Windows)

Install the viewer and iPhone bridge dependencies with `pip install -e ".[viewer,iphone]"`, then run:

```bash
lsl-events-viewer --iphone-bridge
```

On Windows, using PsychoPy Studio's managed environment, run in PowerShell:

```powershell
& "$env:APPDATA\psychopy4\.python\2026.2.5\Scripts\python.exe" -m psychopy_lsl_events.viewer --iphone-bridge
```

Replace `2026.2.5` with your installed Studio version. Install the iPhone extra in that environment
if needed, using `uv pip install --python <Studio-python.exe> -e ".[iphone]"` from this repository.
The viewer starts a BLE bridge, connects to the `iPhoneMarkers` LSL stream, and stops the bridge when
the window closes. Keep the iPhone app open, Bluetooth enabled, and only one bridge running. Grant
Bluetooth and Local Network access to the application running Python if macOS asks. On Windows,
enable Bluetooth and allow the app through the firewall if prompted for LSL networking. Bridge status
appears in the viewer's status bar and in the terminal. Plain string markers appear in the timeline and
**Raw markers** tab; structured start/end markers also appear in the event table and timeline.

The bridge timestamps the first BLE notification on the receiving computer, not the button press on the iPhone.
Bluetooth and OS delays are unknown and variable; measure timing independently before research use.
BLE and LSL are not authenticated or encrypted by this prototype. Use a trusted environment and do not
send sensitive data. The bridge and a recorder must be connected before sending; messages can be lost.

## Example and tests

```bash
PY="$VENV/bin/python"
$PY examples/build_flanker_example.py     # regenerates examples/flanker_lsl_events.psyexp + conditions CSV
$PY tests/test_builder.py                 # loads the .psyexp, compiles Python + JS, checks code, round-trips XML
$PY tests/test_runtime.py                 # runtime logic with a fake outlet (no LSL network needed)
$PY tests/test_viewer.py                  # viewer model + offscreen GUI smoke test
$PY -m unittest discover -s tests -p test_iphone_bridge.py  # BLE framing and bridge
```

Open `examples/flanker_lsl_events.psyexp` in PsychoPy. It runs 2 × (20 s rest + 20 s Flanker block with
20 trials), and then a block-summary modifier.

## Limitations

- In the flow, LSL events look like ordinary loops. Builder offers no plugin hook for custom flow drawing.
- **Online/PsychoJS:** LSL events compile as transparent pass-throughs, and the metadata component is
  Python-only. No markers are sent in the browser.
- LSL inlets only receive samples pushed after they connect. Start LabRecorder first, or set
  *Wait for recorder*.
- A keyboard that got no response gives `rt` = `[]`. Map it in the expression if you prefer, e.g.
  `key_resp.rt if key_resp.keys else None`.
- PsychoPy Studio 2026.2 has a pre-existing undo/redo bug with loops in the flow. It affects LSL events too.
