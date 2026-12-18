"""BLE-to-LSL bridge for the iPhone LSL Emulator."""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import threading

from bleak import BleakClient, BleakScanner
from bleak.exc import BleakError
from pylsl import StreamInfo, StreamOutlet, cf_string, local_clock

SERVICE_UUID = "af86515b-646a-428a-8c59-146906d6f534"
MARKER_UUID = "f3370ed1-769a-4e08-9559-852160f6c0ae"
LOG = logging.getLogger("ble-lsl")
MAX_MARKER_BYTES = 2048
STREAM_NAME = "iPhoneMarkers"


class MarkerAssembler:
    def __init__(self) -> None:
        self.sequence: int | None = None
        self.expected_index = 0
        self.count = 0
        self.payload = bytearray()
        self.received_at = 0.0

    def reset(self) -> None:
        self.sequence = None
        self.payload.clear()

    def add(self, frame: bytes, received_at: float) -> tuple[bytes, float] | None:
        if len(frame) < 5 or frame[0] != 0xA7 or frame[3] == 0:
            LOG.error("Discarding malformed BLE marker frame.")
            self.reset()
            return None
        _, sequence, index, count = frame[:4]
        if index == 0:
            if self.sequence is not None:
                LOG.warning("Discarding incomplete BLE marker.")
            self.sequence = sequence
            self.expected_index = 0
            self.count = count
            self.payload.clear()
            self.received_at = received_at
        if sequence != self.sequence or index != self.expected_index or count != self.count:
            LOG.error("Discarding missing or out-of-order BLE marker frames.")
            self.reset()
            return None
        self.payload.extend(frame[4:])
        if len(self.payload) > MAX_MARKER_BYTES:
            LOG.error("Discarding BLE marker exceeding %d bytes.", MAX_MARKER_BYTES)
            self.reset()
            return None
        self.expected_index += 1
        if self.expected_index == self.count:
            result = bytes(self.payload), self.received_at
            self.reset()
            return result
        return None


def publish_marker(outlet: StreamOutlet, payload: bytes, received_at: float) -> None:
    try:
        marker = payload.decode("utf-8")
    except UnicodeDecodeError:
        LOG.error("Discarding a BLE notification that is not valid UTF-8.")
        return
    if not marker:
        LOG.error("Discarding an empty BLE notification.")
        return
    outlet.push_sample([marker], timestamp=received_at, pushthrough=True)
    LOG.info("Published marker: %r (local LSL timestamp %.6f)", marker, received_at)


async def run_bridge(outlet: StreamOutlet) -> None:
    while True:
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

            events: asyncio.Queue[tuple[float, bytes] | None] = asyncio.Queue()
            assembler = MarkerAssembler()

            def disconnected(_client: BleakClient) -> None:
                events.put_nowait(None)

            def notification(_characteristic: object, data: bytearray) -> None:
                events.put_nowait((local_clock(), bytes(data)))

            async with BleakClient(devices[0], disconnected_callback=disconnected) as client:
                await client.start_notify(MARKER_UUID, notification)
                LOG.info("Subscribed. Send markers from the iPhone study profile.")
                while True:
                    event = await events.get()
                    if event is None:
                        if assembler.sequence is not None:
                            LOG.warning("Discarding incomplete BLE marker after disconnect.")
                        LOG.warning("iPhone disconnected; reconnecting.")
                        break
                    timestamp, payload = event
                    marker = assembler.add(payload, timestamp)
                    if marker is not None:
                        publish_marker(outlet, *marker)
        except (BleakError, TimeoutError) as error:
            LOG.error("Bluetooth error: %s. Retrying in 5 seconds.", error)
            await asyncio.sleep(5)


async def run_bridge_with_parent(outlet: StreamOutlet) -> None:
    loop = asyncio.get_running_loop()
    task = asyncio.create_task(run_bridge(outlet))

    def wait_for_parent() -> None:
        try:
            if sys.stdin is not None:
                sys.stdin.read(1)
        finally:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass

    threading.Thread(target=wait_for_parent, daemon=True).start()
    try:
        await task
    except asyncio.CancelledError:
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Forward iPhone BLE markers to LSL.")
    parser.add_argument("--parent-stdin", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    info = StreamInfo(STREAM_NAME, "Markers", 1, 0, cf_string, "iphone-ble-marker-bridge")
    timestamp_host = "Mac" if sys.platform == "darwin" else "Windows" if sys.platform == "win32" else "local"
    info.desc().append_child_value("timestamp_source", f"{timestamp_host} first BLE notification callback")
    outlet = StreamOutlet(info, chunk_size=0)
    LOG.info("LSL outlet %s started. Timestamps are assigned on this computer.", STREAM_NAME)
    try:
        asyncio.run(run_bridge_with_parent(outlet) if args.parent_stdin else run_bridge(outlet))
    except KeyboardInterrupt:
        pass
    LOG.info("Bridge stopped.")


if __name__ == "__main__":
    main()
