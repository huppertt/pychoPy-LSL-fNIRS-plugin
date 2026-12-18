"""Tests for iPhone BLE framing and marker forwarding."""
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from psychopy_lsl_events.iphone_bridge import MarkerAssembler, publish_marker, run_bridge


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


if __name__ == "__main__":
    unittest.main()
