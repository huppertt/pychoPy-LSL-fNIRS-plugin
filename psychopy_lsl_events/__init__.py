"""PsychoPy plugin: structured JSON event markers over Lab Streaming Layer.

* :mod:`psychopy_lsl_events.protocol` - message format (encode/decode), no PsychoPy dependency
* :mod:`psychopy_lsl_events.runtime` - used by compiled experiments to send markers
* :mod:`psychopy_lsl_events.builder` - Builder "LSL event" flow element and metadata Component
* :mod:`psychopy_lsl_events.viewer` - Qt app that shows received events live (``lsl-events-viewer``)
"""
from .protocol import (  # noqa: F401
    COMPRESSED_PREFIX,
    PROTOCOL_NAME,
    PROTOCOL_VERSION,
    EventCollector,
    EventFlag,
    EventMarker,
    EventRecord,
    decode_marker,
    encode_marker,
)

__version__ = "0.1.0"
