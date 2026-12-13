"""Offline tests for noticing a lost link and reloading the config tree."""
import asyncio
import io
import sys
import types
import unittest
from unittest import mock

import main
from src import ble_adapter
from src.mooshimeter import Mooshimeter
from tests.test_mooshimeter import FakePeripheral, feed, fixture_tree, flt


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

    def test_disconnect_cancels_a_pending_connect(self):
        # A connect() cancelled mid-way (Q during a reconnect) leaves
        # connected False; disconnect() must still release the client
        p = self.peripheral()
        p.client = mock.Mock(disconnect=mock.AsyncMock())
        asyncio.run(p.disconnect())
        p.client.disconnect.assert_awaited_once()


class HangingTests(unittest.TestCase):
    """A Bluetooth call that never answers must not freeze the client."""

    @staticmethod
    async def forever(*args, **kwargs):
        await asyncio.Event().wait()

    def test_disconnect_does_not_hang(self):
        for connected in (False, True):
            p = ble_adapter.BLEPeripheral(types.SimpleNamespace(address='00:11', name='Mooshimeter V.1'))
            p.client = mock.Mock(disconnect=self.forever)
            p.connected = connected
            with mock.patch.object(ble_adapter, 'DISCONNECT_TIMEOUT', 0.05):
                asyncio.run(asyncio.wait_for(p.disconnect(), 1.0))
            self.assertFalse(p.connected)

    def test_stalled_write_drops_the_link_and_frees_the_lock(self):
        class StallingPeripheral(FakePeripheral):
            stall = True
            disconnect = mock.AsyncMock()

            async def write_characteristic(self, uuid, data, response=True):
                if self.stall:
                    await HangingTests.forever()
                await super().write_characteristic(uuid, data, response)

        async def run():
            peripheral = StallingPeripheral()
            meter = Mooshimeter(peripheral)
            with self.assertRaises(ConnectionError):
                await asyncio.wait_for(meter.send_command('ADMIN:TREE'), 1.0)
            peripheral.disconnect.assert_awaited_once()
            peripheral.stall = False
            await asyncio.wait_for(meter.send_command('ADMIN:TREE'), 1.0)  # Not stuck behind the lock
            return peripheral
        with mock.patch('src.mooshimeter.WRITE_TIMEOUT', 0.05):
            self.assertEqual(len(asyncio.run(run()).writes), 1)


class ReconnectCancelTests(unittest.TestCase):
    def test_interrupted_reconnect_stops_its_attempt(self):
        # Ctrl-C cancels the main task while a reconnect attempt runs. The
        # attempt must stop too: it redirects stdout and may connect anew.
        with mock.patch.object(main.MooshimeterTerminal, '_setup_keyboard',
                               lambda t: setattr(t, 'keyboard_method', None)):
            t = main.MooshimeterTerminal()
        t.display_readings = lambda: None  # Not configured: no ranges to show
        t.mooshimeter = types.SimpleNamespace(disconnect=mock.AsyncMock(), peripheral=None)
        stdout = sys.stdout

        async def run():
            reconnect = asyncio.create_task(t._reconnect(lambda: 'reconnecting'))
            await asyncio.sleep(0.05)  # The attempt is now in its 2 s wait
            reconnect.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await reconnect
            return [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
        left = asyncio.run(run())
        self.assertEqual(left, [])
        self.assertIs(sys.stdout, stdout)


TIMEOUT = 0.1  # The client's tree timeout in these tests


class TreeReplyPeripheral(FakePeripheral):
    """Answers ADMIN:TREE requests; the first reply is slow. Most of it
    arrives just before the client times out; its last 7 bytes arrive
    tail_at seconds after the request, or never (None). The tail starts
    with byte 1 (ADMIN:TREE's shortcode) and a plausible length, so parsed
    on its own it swallows what follows. Later replies are prompt."""

    SPLIT = 428

    def __init__(self, tail_at):
        super().__init__()
        self.tail_at = tail_at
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
            if self.tail_at is not None:
                loop.call_later(self.tail_at, self.deliver, self.reply[self.SPLIT:])
        else:
            loop.call_later(0.05, self.deliver, self.reply)


class TreeRetryTests(unittest.TestCase):
    def load(self, tail_at):
        """Load the tree with 2 attempts, wait until the tail is in, then
        send one CH1 reading; return (requests sent, readings received)."""
        async def run():
            peripheral = TreeReplyPeripheral(tail_at)
            meter = Mooshimeter(peripheral)
            peripheral.meter = meter
            await meter.load_tree(timeout=TIMEOUT, attempts=2)
            await asyncio.sleep(3 * TIMEOUT)
            values = []
            meter.attach_callback('CH1:VALUE', lambda m, v: values.append(round(v, 4)))
            peripheral.deliver([meter.tree.get_node_at_longname('CH1:VALUE').code] + flt(1.5))
            return meter, len(peripheral.writes), values
        meter, requests, values = asyncio.run(run())
        self.assertTrue(meter.tree_loaded.is_set())
        self.assertIsNotNone(meter.tree.get_node_at_longname('CH1:VALUE'))
        return requests, values

    def test_late_tail_completes_the_first_reply(self):
        self.assertEqual(self.load(tail_at=TIMEOUT + 0.02)[1], [1.5])

    def test_tail_after_a_long_pause(self):
        # The tail comes after the retry's reply: it must neither spoil the
        # retry nor, once the tree is in, swallow the readings behind it
        self.assertEqual(self.load(tail_at=2 * TIMEOUT + 0.02)[1], [1.5])

    def test_abandoned_reply_does_not_spoil_the_retry(self):
        self.assertEqual(self.load(tail_at=None), (2, [1.5]))


if __name__ == '__main__':
    unittest.main()
