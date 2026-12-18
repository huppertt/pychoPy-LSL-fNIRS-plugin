"""Tests for iPhone BLE framing and marker forwarding."""
import asyncio
import json
import threading
import unittest
import uuid
from unittest.mock import AsyncMock, Mock, patch

import pylsl

from psychopy_lsl_events.iphone_bridge import (
    MarkerAssembler, publish_marker, run_bridge, run_bridge_with_parent,
)
from psychopy_lsl_events.protocol import EventCollector


class MarkerAssemblerTests(unittest.TestCase):
    def test_fragmented_utf8_uses_first_frame_timestamp(self):
        assembler = MarkerAssembler()
        self.assertIsNone(assembler.add(b"\xa7\x07\x00\x02caf\xc3", 42.5))
        self.assertEqual(assembler.add(b"\xa7\x07\x01\x02\xa9", 43.0), ("café".encode(), 42.5))

    def test_invalid_or_incomplete_frames_do_not_contaminate_next_marker(self):
        assembler = MarkerAssembler()
        self.assertIsNone(assembler.add(b"\xa7\x01\x00\x03one", 1.0))
        with self.assertLogs("ble-lsl", level="ERROR"):
            self.assertIsNone(assembler.add(b"\xa7\x01\x02\x03three", 2.0))
            self.assertIsNone(assembler.add(b"\xa7\x01\x00\x01" + b"x" * 2049, 3.0))
            self.assertIsNone(assembler.add(b"hello", 4.0))
        self.assertEqual(assembler.add(b"\xa7\x02\x00\x01ok", 5.0), (b"ok", 5.0))

    def test_invalid_utf8_and_empty_markers_are_not_published(self):
        outlet = Mock()
        with self.assertLogs("ble-lsl", level="ERROR"):
            publish_marker(outlet, b"\xff", 1.0)
            publish_marker(outlet, b"", 2.0)
        outlet.push_sample.assert_not_called()


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_forward_and_reconnect_use_first_notification_time(self):
        outlet = Mock()
        client = Mock()
        disconnect = None

        async def subscribe(_uuid, callback):
            callback(None, bytearray(b"\xa7\x01\x00\x02hello "))
            callback(None, bytearray(b"\xa7\x01\x01\x02world"))
            disconnect(client)

        client.start_notify = subscribe
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)

        def make_client(_device, disconnected_callback):
            nonlocal disconnect
            disconnect = disconnected_callback
            return client

        scanner = AsyncMock(side_effect=[[object()], asyncio.CancelledError()])
        with (
            patch("psychopy_lsl_events.iphone_bridge.BleakScanner.discover", scanner),
            patch("psychopy_lsl_events.iphone_bridge.BleakClient", make_client),
            patch("psychopy_lsl_events.iphone_bridge.local_clock", side_effect=[42.5, 43.0]),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await run_bridge(outlet)
        outlet.push_sample.assert_called_once_with(["hello world"], timestamp=42.5, pushthrough=True)
        self.assertEqual(scanner.await_count, 2)

    async def test_parent_shutdown_disconnects_client(self):
        client = Mock()
        subscribed = asyncio.Event()
        close_parent = threading.Event()

        async def subscribe(_uuid, _callback):
            subscribed.set()

        client.start_notify = subscribe
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)
        parent_input = Mock()
        parent_input.read.side_effect = lambda _size: close_parent.wait(5)
        with (
            patch("psychopy_lsl_events.iphone_bridge.sys.stdin", parent_input),
            patch("psychopy_lsl_events.iphone_bridge.BleakScanner.discover", AsyncMock(return_value=[object()])),
            patch("psychopy_lsl_events.iphone_bridge.BleakClient", return_value=client),
        ):
            task = asyncio.create_task(run_bridge_with_parent(Mock()))
            try:
                await asyncio.wait_for(subscribed.wait(), 5)
                close_parent.set()
                await asyncio.wait_for(task, 5)
            finally:
                close_parent.set()
                if not task.done():
                    task.cancel()
        client.__aexit__.assert_awaited_once()

    async def test_ble_frames_reach_real_lsl_inlet(self):
        stream_name = "iPhoneBridgeTest_" + uuid.uuid4().hex
        info = pylsl.StreamInfo(stream_name, "Markers", 1, 0, pylsl.cf_string, stream_name)
        outlet = pylsl.StreamOutlet(info)
        streams = await asyncio.to_thread(pylsl.resolve_byprop, "name", stream_name, 1, 5)
        self.assertEqual(len(streams), 1)
        inlet = pylsl.StreamInlet(streams[0])
        await asyncio.to_thread(inlet.open_stream, 5)
        self.assertTrue(await asyncio.to_thread(outlet.wait_for_consumers, 5))

        event_uuid = uuid.uuid4().hex
        messages = [
            {"v": 1, "class": "Block", "uuid": event_uuid, "flag": "start", "task": {"name": "test"}},
            {"v": 1, "class": "Block", "uuid": event_uuid, "flag": "end"},
            {"v": 1, "class": "Block", "uuid": event_uuid, "flag": "mod", "resp": {"review_tag": "followup"}},
        ]
        client = Mock()
        disconnect = None

        async def subscribe(_uuid, callback):
            for sequence, message in enumerate(messages):
                payload = json.dumps(message).encode("utf-8")
                midpoint = len(payload) // 2
                callback(None, bytearray([0xA7, sequence, 0, 2]) + payload[:midpoint])
                callback(None, bytearray([0xA7, sequence, 1, 2]) + payload[midpoint:])
            disconnect(client)

        client.start_notify = subscribe
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)

        def make_client(_device, disconnected_callback):
            nonlocal disconnect
            disconnect = disconnected_callback
            return client

        with (
            patch("psychopy_lsl_events.iphone_bridge.BleakScanner.discover", AsyncMock(side_effect=[[object()], asyncio.CancelledError()])),
            patch("psychopy_lsl_events.iphone_bridge.BleakClient", make_client),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await run_bridge(outlet)
        collector = EventCollector()
        for expected in messages:
            sample, timestamp = await asyncio.to_thread(inlet.pull_sample, 5)
            self.assertIsNotNone(sample)
            self.assertEqual(json.loads(sample[0]), expected)
            collector.add(sample[0], timestamp)
        record = collector.events[event_uuid]
        self.assertIsNotNone(record.onset)
        self.assertIsNotNone(record.offset)
        self.assertEqual(record.task, {"name": "test"})
        self.assertEqual(record.response, {"review_tag": "followup"})
        inlet.close_stream()


if __name__ == "__main__":
    unittest.main()
