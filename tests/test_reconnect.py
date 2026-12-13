"""Offline tests for noticing a lost link and reloading the config tree."""
import asyncio
import types
import unittest
from unittest import mock

import main
from src.mooshimeter import Mooshimeter
from tests.test_mooshimeter import FIXTURE, FakePeripheral


class LinkLostTests(unittest.TestCase):
    def setUp(self):
        with mock.patch.object(main.MooshimeterTerminal, '_setup_keyboard',
                               lambda t: setattr(t, 'keyboard_method', None)):
            self.t = main.MooshimeterTerminal()
        self.t.mooshimeter = Mooshimeter(FakePeripheral())

    def with_client(self, client):
        self.t.mooshimeter.peripheral.client = client
        return self.t._link_lost()

    def test_connected(self):
        self.assertFalse(self.with_client(types.SimpleNamespace(is_connected=True)))

    def test_disconnected(self):
        self.assertTrue(self.with_client(types.SimpleNamespace(is_connected=False)))

    def test_no_client_after_a_failed_reconnect(self):
        # BleakClient(...) raised in BLEPeripheral.connect: the client stays None.
        # Treating that as connected would stop the reconnect attempts for good.
        self.assertTrue(self.with_client(None))


class TreeReplyPeripheral(FakePeripheral):
    """Answers ADMIN:TREE requests. The first reply is slow: most of it
    arrives just before the client times out, its last 7 bytes just after;
    the second reply is prompt. The stale tail starts with byte 1 (ADMIN:TREE's shortcode)
    and a plausible length, so parsed on its own it swallows the next reply."""

    SPLIT = 428

    def __init__(self, timeout):
        super().__init__()
        self.timeout = timeout
        self.seq = 0
        tree = open(FIXTURE, 'rb').read()
        self.reply = [1, len(tree) & 0xFF, len(tree) >> 8] + list(tree)

    def deliver(self, data):
        for i in range(0, len(data), 19):
            self.meter._handle_notification(bytearray([self.seq] + data[i:i + 19]))
            self.seq = (self.seq + 1) & 0xFF

    async def write_characteristic(self, uuid, data, response=True):
        await super().write_characteristic(uuid, data, response)
        loop = asyncio.get_running_loop()
        if len(self.writes) == 1:
            loop.call_later(self.timeout - 0.01, self.deliver, self.reply[:self.SPLIT])
            loop.call_later(self.timeout + 0.02, self.deliver, self.reply[self.SPLIT:])
        else:
            loop.call_later(0.05, self.deliver, self.reply)


class TreeRetryTests(unittest.TestCase):
    def test_late_tail_of_a_timed_out_reply_does_not_spoil_the_retry(self):
        async def load():
            peripheral = TreeReplyPeripheral(timeout=0.1)
            meter = Mooshimeter(peripheral)
            peripheral.meter = meter
            await meter.load_tree(timeout=0.1, attempts=2, quiet=0.1)
            return meter
        meter = asyncio.run(load())
        self.assertTrue(meter.tree_loaded.is_set())
        self.assertIsNotNone(meter.tree.get_node_at_longname('CH1:VALUE'))


if __name__ == '__main__':
    unittest.main()
