"""macOS BLE-to-LSL bridge for the iPhone LSL Emulator."""
from __future__ import annotations

import asyncio
import logging
import threading

from bleak import BleakClient, BleakScanner
from bleak.exc import BleakError
from pylsl import StreamInfo, StreamOutlet, cf_string, local_clock

SERVICE_UUID = "af86515b-646a-428a-8c59-146906d6f534"
MARKER_UUID = "f3370ed1-769a-4e08-9559-852160f6c0ae"
LOG = logging.getLogger("ble-lsl")
MAX_MARKER_BYTES = 2048


class MarkerAssembler:
    def __init__(self) -> None:
        self.sequence = None
        self.expected_index = 0
        self.count = 0
        self.payload = bytearray()
        self.received_at = 0.0

    def add(self, frame: bytes, received_at: float):
        if len(frame) < 5 or frame[0] != 0xA7 or frame[3] == 0:
            LOG.error("Discarding malformed BLE marker frame.")
            self.sequence = None
            self.payload.clear()
            return None
        _, sequence, index, count = frame[:4]
        if index == 0:
            self.sequence, self.expected_index, self.count = sequence, 0, count
            self.payload.clear()
            self.received_at = received_at
        if sequence != self.sequence or index != self.expected_index or count != self.count:
            LOG.error("Discarding missing or out-of-order BLE marker frames.")
            self.sequence = None
            self.payload.clear()
            return None
        self.payload.extend(frame[4:])
        if len(self.payload) > MAX_MARKER_BYTES:
            LOG.error("Discarding oversized BLE marker.")
            self.sequence = None
            self.payload.clear()
            return None
        self.expected_index += 1
        if self.expected_index == self.count:
            result = bytes(self.payload), self.received_at
            self.sequence = None
            self.payload.clear()
            return result
        return None


async def _listen(outlet: StreamOutlet, stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            LOG.info("Scanning for the iPhone BLE marker service...")
            devices = await BleakScanner.discover(timeout=5.0, service_uuids=[SERVICE_UUID])
            if not devices:
                LOG.warning("No iPhone found. Keep the app open and Bluetooth enabled.")
                await asyncio.sleep(2)
                continue
            if len(devices) != 1:
                LOG.error("Found %d matching devices; leave only one app advertising.", len(devices))
                await asyncio.sleep(2)
                continue

            events: asyncio.Queue[bytes | None] = asyncio.Queue()
            assembler = MarkerAssembler()

            def disconnected(_client: BleakClient) -> None:
                events.put_nowait(None)

            def notification(_characteristic: object, data: bytearray) -> None:
                events.put_nowait(bytes(data))

            async with BleakClient(devices[0], disconnected_callback=disconnected) as client:
                await client.start_notify(MARKER_UUID, notification)
                LOG.info("Subscribed to iPhone markers.")
                while not stop.is_set():
                    try:
                        event = await asyncio.wait_for(events.get(), timeout=0.5)
                    except asyncio.TimeoutError:
                        continue
                    if event is None:
                        LOG.warning("iPhone disconnected; reconnecting.")
                        break
                    result = assembler.add(event, local_clock())
                    if result is None:
                        continue
                    payload, timestamp = result
                    try:
                        marker = payload.decode("utf-8")
                    except UnicodeDecodeError:
                        LOG.error("Discarding BLE marker that is not valid UTF-8.")
                        continue
                    if marker:
                        outlet.push_sample([marker], timestamp=timestamp, pushthrough=True)
        except (BleakError, TimeoutError) as error:
            LOG.error("Bluetooth error: %s. Retrying in 5 seconds.", error)
            stop.wait(5)


def bridge_main(stop: threading.Event) -> None:
    """Create iPhoneMarkers LSL outlet and listen to the iPhone BLE service."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    info = StreamInfo("iPhoneMarkers", "Markers", 1, 0, cf_string, "iphone-ble-marker-bridge")
    info.desc().append_child_value("timestamp_source", "Mac first BLE notification callback")
    outlet = StreamOutlet(info, chunk_size=0)
    LOG.info("LSL outlet iPhoneMarkers started.")
    try:
        asyncio.run(_listen(outlet, stop))
    except RuntimeError as error:
        if not stop.is_set():
            raise error
