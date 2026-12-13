"""Offline tests for the Mooshimeter protocol code.

Uses a config tree captured from a real meter (fixtures/tree.bin).
Run with: python -m unittest discover tests
"""
import asyncio
import os
import struct
import unittest

from src.mooshimeter import Mooshimeter

FIXTURE = os.path.join(os.path.dirname(__file__), 'fixtures', 'tree.bin')


def fixture_tree() -> list:
    """The captured config tree, as the ADMIN:TREE payload bytes."""
    with open(FIXTURE, 'rb') as f:
        return list(f.read())


def feed(meter, payload, seq):
    """Feed one SEROUT notification with this sequence byte; return the next one."""
    meter._handle_notification(bytearray([seq] + payload))
    return (seq + 1) & 0xFF


class FakePeripheral:
    """Records writes instead of sending them over BLE."""

    def __init__(self):
        self.writes = []

    async def write_characteristic(self, uuid, data, response=True):
        self.writes.append(bytes(data))


def load_tree(meter):
    """Load the captured config tree into a Mooshimeter, as if read from the meter."""
    meter.tree.get_node_at_longname('ADMIN:TREE').notification_handler(meter, fixture_tree())


def flt(value):
    return list(struct.pack('<f', value))


class MeterTestCase(unittest.TestCase):
    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.peripheral = FakePeripheral()
        self.meter = Mooshimeter(self.peripheral)
        load_tree(self.meter)
        self.ch1 = self.code('CH1:VALUE')
        self.values = []
        self.meter.attach_callback('CH1:VALUE', lambda m, v: self.values.append(round(v, 4)))
        self.seq = 0

    def tearDown(self):
        self.loop.close()
        asyncio.set_event_loop(None)

    def code(self, longname):
        return self.meter.tree.get_node_at_longname(longname).code

    def packet(self, payload, seq=None):
        """Feed one SEROUT notification; the sequence byte counts up by default."""
        self.seq = feed(self.meter, payload, self.seq if seq is None else seq)


class TreeTests(MeterTestCase):
    def test_tree_loaded_event_and_crc(self):
        self.assertTrue(self.meter.tree_loaded.is_set())
        self.assertIsNotNone(self.meter.tree.get_node_at_longname('ADMIN:CRC32').value)

    def test_expected_nodes(self):
        for name in ['CH1:MAPPING:CURRENT', 'CH2:MAPPING:VOLTAGE', 'SHARED:RESISTANCE',
                     'SHARED:DIODE', 'SAMPLING:TRIGGER', 'PCB_VERSION']:
            self.assertIsNotNone(self.meter.tree.get_node_at_longname(name), name)


class ParserTests(MeterTestCase):
    def test_value_split_across_packets(self):
        v = flt(1.5)
        self.packet([self.ch1] + v[:2])
        self.packet(v[2:])
        self.assertEqual(self.values, [1.5])

    def test_unknown_shortcode_does_not_block_later_values(self):
        self.packet([0x7E, 1, 2, 3])  # not a valid shortcode
        self.packet([self.ch1] + flt(2.0))
        self.assertEqual(self.values, [2.0])

    def test_zero_length_string_does_not_swallow_buffer(self):
        name = self.code('NAME')
        self.packet([name, 0, 0, self.ch1] + flt(3.0))
        self.assertEqual(self.values, [3.0])

    def test_misread_long_length_does_not_stall_parser(self):
        # After a lost packet, a byte can be misread as NAME's shortcode with
        # a huge length; the parser must not wait for 61440 bytes
        name = self.code('NAME')
        self.packet([name, 0x00, 0xF0, 1, 2, 3], seq=40)
        self.packet([self.ch1] + flt(4.0))
        self.assertEqual(self.values, [4.0])

    def test_failing_handler_does_not_block_parser(self):
        calls = []

        def handler(m, v):
            calls.append(v)
            if len(calls) == 1:
                raise ValueError('boom')
        self.meter.attach_callback('CH1:VALUE', handler)
        self.packet([self.ch1] + flt(1.0) + [self.ch1] + flt(2.0))
        self.assertEqual([round(c, 4) for c in calls], [1.0, 2.0])
        self.assertEqual(self.meter.aggregate, [])

    def test_sequence_jump_drops_partial_message(self):
        v = flt(1.5)
        self.packet([self.ch1] + v[:2], seq=10)
        self.packet([self.ch1] + v, seq=12)  # 11 was lost
        self.assertEqual(self.values, [1.5])

    def test_misread_after_sequence_jump_does_not_swallow_readings(self):
        # The packet after a lost one can start mid-message. If its first
        # bytes read as CH1:BUF with a plausible length (900), waiting for
        # those bytes would swallow about 23 s of readings at 125 Hz / 32
        buf = self.code('CH1:BUF')
        self.packet([self.ch1] + flt(1.0)[:2], seq=10)
        self.packet([buf, 0x84, 0x03] + [0] * 16, seq=12)  # 11 was lost
        self.packet([self.ch1] + flt(2.0))
        self.assertEqual(self.values, [2.0])

    def test_misread_after_dropped_data_does_not_swallow_readings(self):
        # Any drop, not only a lost packet, leaves the stream at an unknown
        # point: here an unknown shortcode drops the rest of the packet
        buf = self.code('CH1:BUF')
        self.assertNotIn(0x7E, self.meter.code_list)
        self.packet([self.ch1] + flt(1.0) + [0x7E, 0, 0])
        self.packet([buf, 0x84, 0x03] + [0] * 16)
        self.packet([self.ch1] + flt(2.0))
        self.assertEqual(self.values, [1.0, 2.0])

    def test_sequence_jump_right_after_wrap_to_zero(self):
        v = flt(1.5)
        self.packet([self.ch1] + v[:2], seq=255)
        self.packet(v[2:] + [self.ch1] + v[:1], seq=0)
        self.packet([self.ch1] + v, seq=2)  # 1 was lost
        self.assertEqual(self.values, [1.5, 1.5])


class SendTests(MeterTestCase):
    def test_send_sequence_counts_up_and_wraps(self):
        async def send_many():
            for _ in range(258):
                await self.meter.send_command('SAMPLING:TRIGGER 2')
        self.loop.run_until_complete(send_many())
        seqs = [w[0] for w in self.peripheral.writes]
        self.assertEqual(seqs[:3], [0, 1, 2])
        self.assertEqual(seqs[255:], [255, 0, 1])

    def test_write_command_encoding(self):
        self.loop.run_until_complete(self.meter.send_command('SAMPLING:TRIGGER 2'))
        trigger = self.code('SAMPLING:TRIGGER')
        self.assertEqual(self.peripheral.writes[0][1:], bytes([trigger | 0x80, 2]))

    def test_writes_never_overlap(self):
        # bleak on macOS hangs if two writes to one characteristic overlap
        in_flight = []

        async def slow_write(uuid, data, response=True):
            in_flight.append(data)
            self.assertEqual(len(in_flight), 1, 'overlapping writes')
            await asyncio.sleep(0.01)
            in_flight.remove(data)
            self.peripheral.writes.append(bytes(data))
        self.peripheral.write_characteristic = slow_write

        async def send_concurrently():
            await asyncio.gather(*(self.meter.send_command('PCB_VERSION') for _ in range(5)))
        self.loop.run_until_complete(send_concurrently())
        self.assertEqual([w[0] for w in self.peripheral.writes], [0, 1, 2, 3, 4])

    def test_keepalive_runs_after_unlock_and_stops_on_disconnect(self):
        import src.mooshimeter as mooshimeter_module
        self.peripheral.connected = True

        async def disconnect():
            self.peripheral.connected = False
        self.peripheral.disconnect = disconnect

        async def run():
            original = mooshimeter_module.KEEPALIVE_INTERVAL
            mooshimeter_module.KEEPALIVE_INTERVAL = 0.01
            try:
                await self.meter.unlock()
                await asyncio.sleep(0.035)
                await self.meter.disconnect()
                sent = len(self.peripheral.writes)
                await asyncio.sleep(0.03)
                return sent
            finally:
                mooshimeter_module.KEEPALIVE_INTERVAL = original
        sent = self.loop.run_until_complete(run())
        pcb = self.code('PCB_VERSION')
        keepalives = [w for w in self.peripheral.writes if w[1:] == bytes([pcb])]
        self.assertGreaterEqual(len(keepalives), 2)
        self.assertEqual(len(self.peripheral.writes), sent, 'keep-alive kept running after disconnect')

    def test_failed_connect_raises(self):
        self.peripheral.connected = False
        self.peripheral.name = 'Mooshimeter V.1'

        async def connect(timeout=30.0):
            return False  # BLEPeripheral.connect reports failure this way
        self.peripheral.connect = connect
        with self.assertRaises(ConnectionError):
            self.loop.run_until_complete(self.meter.connect())

    def test_chooser_accepts_child_name(self):
        async def send():
            await self.meter.send_command('SHARED RESISTANCE')
            await self.meter.send_command('CH1:MAPPING shared')
        self.loop.run_until_complete(send())
        index = self.meter.tree.get_node_at_longname
        self.assertEqual([w[1:] for w in self.peripheral.writes], [
            bytes([self.code('SHARED') | 0x80, index('SHARED:RESISTANCE').get_index()]),
            bytes([self.code('CH1:MAPPING') | 0x80, index('CH1:MAPPING:SHARED').get_index()]),
        ])

    def test_unsendable_command_raises(self):
        # Callers take a normal return as "sent": a command that can't be
        # sent must not look like one that was
        for cmd in ('SHARED NO_SUCH_CHOICE', 'NO:SUCH:NODE 1', 'CH1', 'ADMIN:TREE 1'):
            with self.subTest(cmd=cmd), self.assertRaises(ValueError):
                self.loop.run_until_complete(self.meter.send_command(cmd))
        self.assertEqual(self.peripheral.writes, [])



if __name__ == '__main__':
    unittest.main()
