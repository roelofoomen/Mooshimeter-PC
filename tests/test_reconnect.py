"""Offline tests for noticing a lost link and reloading the config tree."""
import asyncio
import io
import sys
import types
import unittest
from unittest import mock

import main
from src import ble_adapter
from src.byte_pack import BytePack
from src.mooshimeter import Mooshimeter
from tests.test_mooshimeter import FakePeripheral, feed, fixture_tree, flt


def make_peripheral():
    return ble_adapter.BLEPeripheral(types.SimpleNamespace(address='00:11', name='Mooshimeter V.1'))


async def forever(*args, **kwargs):
    """A Bluetooth call that never answers."""
    await asyncio.Event().wait()


class ConnectedFlagTests(unittest.TestCase):
    """The main loop reconnects while peripheral.connected is False."""

    def test_false_when_the_client_cannot_be_created(self):
        p = make_peripheral()
        with mock.patch.object(ble_adapter, 'BleakClient', side_effect=RuntimeError('adapter gone')):
            self.assertFalse(asyncio.run(p.connect()))
        self.assertIsNone(p.client)
        self.assertFalse(p.connected)

    def test_false_after_an_unexpected_disconnect(self):
        p = make_peripheral()
        p.connected = True
        p._on_disconnect(None)
        self.assertFalse(p.connected)


class HangingTests(unittest.TestCase):
    """A Bluetooth call that never answers must not freeze the client."""

    def test_disconnect_does_not_hang(self):
        # Also with connected False: a link the OS still holds after a
        # failed service discovery must be released
        for connected in (False, True):
            p = make_peripheral()
            p.client = mock.Mock(disconnect=mock.AsyncMock(side_effect=forever))
            p.connected = connected
            with mock.patch.object(ble_adapter, 'DISCONNECT_TIMEOUT', 0.05):
                asyncio.run(asyncio.wait_for(p.disconnect(), 1.0))
            p.client.disconnect.assert_awaited_once()
            self.assertFalse(p.connected)

    def test_stalled_gatt_call_drops_the_link(self):
        # Without a limit a stalled write holds the write lock, and every
        # command behind it, until the stack drops the link ~30 s later
        p = make_peripheral()
        p.client = mock.Mock(write_gatt_char=forever, read_gatt_char=forever,
                             start_notify=forever, disconnect=mock.AsyncMock())
        uuid = types.SimpleNamespace(as_string=lambda: 'serin')
        calls = [lambda: p.write_characteristic(uuid, b'x'), lambda: p.read_characteristic(uuid),
                 lambda: p.enable_notifications(uuid, print)]
        with mock.patch.object(ble_adapter, 'GATT_TIMEOUT', 0.05):
            for call in calls:
                p.connected = True
                with self.assertRaises(ConnectionError):
                    asyncio.run(asyncio.wait_for(call(), 1.0))
                self.assertFalse(p.connected)
        self.assertEqual(p.client.disconnect.await_count, 3)


class ReconnectSameMeterTests(unittest.TestCase):
    def test_reconnect_ignores_a_stronger_other_meter(self):
        with mock.patch.object(main.MooshimeterTerminal, '_setup_keyboard',
                               lambda t: setattr(t, 'keyboard_method', None)):
            t = main.MooshimeterTerminal()
        ours = types.SimpleNamespace(address='AA', name='Mooshimeter V.1', rssi=-80)
        other = types.SimpleNamespace(address='BB', name='Mooshimeter V.1', rssi=-40)
        connected = []

        class FakeMeter:
            def __init__(self, peripheral):
                self.peripheral = peripheral
                connected.append(peripheral.address)
            async def connect(self, timeout): pass
            async def load_tree(self): pass
            async def unlock(self): pass
            async def disconnect(self): pass

        async def run():
            with mock.patch.object(main.BLEAdapter, 'scan', mock.AsyncMock(return_value=[ours])), \
                    mock.patch.object(main, 'Mooshimeter', FakeMeter), \
                    mock.patch('asyncio.sleep', mock.AsyncMock()), \
                    mock.patch.object(t, 'configure_meter', mock.AsyncMock()):
                self.assertTrue(await t.scan_and_connect())   # First connect: the only meter
                main.BLEAdapter.scan.return_value = [ours, other]
                self.assertTrue(await t._reconnect_attempt())  # Ours again, not the stronger one
                main.BLEAdapter.scan.return_value = [other]
                self.assertFalse(await t._reconnect_attempt())  # Only the other one: keep looking
        asyncio.run(run())
        self.assertEqual(connected, ['AA', 'AA'])
        self.assertIn('AA', t.last_connect_error)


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
        b = BytePack()
        b.put(Mooshimeter(self).tree.get_node_at_longname('ADMIN:TREE').code)
        b.put(len(fixture_tree()), 2)
        self.reply = b.bytes + fixture_tree()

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
        """Load the tree with 2 attempts and attach a CH1 callback, as the
        client does. Once every reply and tail is in, send one CH1 reading;
        return (requests sent, readings received)."""
        async def run():
            loop = asyncio.get_running_loop()
            peripheral = TreeReplyPeripheral(tail_at)
            meter = Mooshimeter(peripheral)
            peripheral.meter = meter
            start = loop.time()
            await meter.load_tree(timeout=TIMEOUT, attempts=2)
            values = []
            meter.attach_callback('CH1:VALUE', lambda m, v: values.append(round(v, 4)))
            # The retry's reply comes 0.05 s after the retry at TIMEOUT
            last = max(tail_at or 0, TIMEOUT + 0.05)
            await asyncio.sleep(max(0, start + last + 0.03 - loop.time()))
            peripheral.deliver([meter.tree.get_node_at_longname('CH1:VALUE').code] + flt(1.5))
            return meter, len(peripheral.writes), values
        meter, requests, values = asyncio.run(run())
        self.assertTrue(meter.tree_loaded.is_set())
        self.assertIsNotNone(meter.tree.get_node_at_longname('CH1:VALUE'))
        return requests, values

    def test_late_tail_completes_the_first_reply(self):
        # The retry's full reply then arrives after the tree loaded: it must
        # not replace the tree and with it the callbacks attached since
        self.assertEqual(self.load(tail_at=TIMEOUT + 0.02)[1], [1.5])

    def test_tail_after_a_long_pause(self):
        # The tail comes after the retry's reply: it must neither spoil the
        # retry nor, once the tree is in, swallow the readings behind it
        self.assertEqual(self.load(tail_at=2 * TIMEOUT + 0.02)[1], [1.5])

    def test_abandoned_reply_does_not_spoil_the_retry(self):
        self.assertEqual(self.load(tail_at=None), (2, [1.5]))


if __name__ == '__main__':
    unittest.main()
