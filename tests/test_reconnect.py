"""Offline tests for noticing a lost link and reloading the config tree."""
import asyncio
import types
import unittest
from unittest import mock

from src import ble_adapter
from src.mooshimeter import Mooshimeter
from tests.test_mooshimeter import FakePeripheral, feed, fixture_tree


class ConnectedFlagTests(unittest.TestCase):
    """The main loop reconnects while peripheral.connected is False."""

    def peripheral(self):
        return ble_adapter.BLEPeripheral(types.SimpleNamespace(address='00:11', name='Mooshimeter V.1'))

    def test_false_when_the_client_cannot_be_created(self):
        p = self.peripheral()
        with mock.patch.object(ble_adapter, 'BleakClient', side_effect=RuntimeError('adapter gone')):
            self.assertFalse(asyncio.run(p.connect()))
        self.assertIsNone(p.client)
        self.assertFalse(p.connected)

    def test_false_after_an_unexpected_disconnect(self):
        p = self.peripheral()
        p.connected = True
        p._on_disconnect(None)
        self.assertFalse(p.connected)


TIMEOUT = 0.1  # The client's tree timeout in these tests


class TreeReplyPeripheral(FakePeripheral):
    """Answers ADMIN:TREE requests; the first reply is slow. Most of it
    arrives just before the client times out. With tail_late, its last
    7 bytes arrive just after; otherwise they never do. The tail starts
    with byte 1 (ADMIN:TREE's shortcode) and a plausible length, so parsed
    on its own it swallows the next reply. Later replies are prompt."""

    SPLIT = 428

    def __init__(self, tail_late):
        super().__init__()
        self.tail_late = tail_late
        self.seq = 0
        tree = fixture_tree()
        self.reply = [1, len(tree) & 0xFF, len(tree) >> 8] + tree

    def deliver(self, data):
        for i in range(0, len(data), 19):
            self.seq = feed(self.meter, data[i:i + 19], self.seq)

    async def write_characteristic(self, uuid, data, response=True):
        await super().write_characteristic(uuid, data, response)
        loop = asyncio.get_running_loop()
        if len(self.writes) == 1:
            loop.call_later(TIMEOUT - 0.01, self.deliver, self.reply[:self.SPLIT])
            if self.tail_late:
                loop.call_later(TIMEOUT + 0.02, self.deliver, self.reply[self.SPLIT:])
        else:
            loop.call_later(0.05, self.deliver, self.reply)


class TreeRetryTests(unittest.TestCase):
    def load(self, tail_late):
        async def run():
            peripheral = TreeReplyPeripheral(tail_late)
            meter = Mooshimeter(peripheral)
            peripheral.meter = meter
            await meter.load_tree(timeout=TIMEOUT, attempts=2)
            return meter, peripheral
        meter, peripheral = asyncio.run(run())
        self.assertTrue(meter.tree_loaded.is_set())
        self.assertIsNotNone(meter.tree.get_node_at_longname('CH1:VALUE'))
        return len(peripheral.writes)

    def test_late_tail_completes_the_first_reply(self):
        self.assertEqual(self.load(tail_late=True), 1)  # No second request

    def test_abandoned_reply_does_not_spoil_the_retry(self):
        self.assertEqual(self.load(tail_late=False), 2)


if __name__ == '__main__':
    unittest.main()
