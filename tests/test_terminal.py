"""Offline tests for the terminal client (main.py), against a fake meter.

The config tree is the one captured from a real meter (fixtures/tree.bin);
commands are recorded instead of sent over BLE.
Run with: python -m unittest discover -s tests -t .
"""
import asyncio
import ctypes  # Imported before tests fake os.name = "nt"; its import checks it
import io
import unittest
from unittest import mock

import main
from src.mooshimeter import Mooshimeter
from tests.test_mooshimeter import FakePeripheral, load_tree


class TerminalHarness:
    """A MooshimeterTerminal wired to a fake meter, configured as after a connect."""

    async def setup(self):
        # No keyboard: the real setup would put the test's terminal in cbreak mode
        with mock.patch.object(main.MooshimeterTerminal, '_setup_keyboard',
                               lambda t: setattr(t, 'keyboard_method', None)):
            self.t = main.MooshimeterTerminal()
        peripheral = FakePeripheral()
        peripheral.can_read_rssi = True
        meter = Mooshimeter(peripheral)
        load_tree(meter)
        self.meter = meter
        self.t.mooshimeter = meter

        self.sent = []
        self.fail_on = None  # A command whose write fails, as on a BLE error with the link still up
        self.accepting_at_sampling = []  # (ch1, ch2) accepting flags at each SAMPLING: command
        original_send = meter.send_command

        async def send(cmd):
            self.sent.append(cmd)
            if cmd.startswith('SAMPLING:'):
                self.accepting_at_sampling.append((self.t.accepting['ch1'], self.t.accepting['ch2']))
            if cmd == self.fail_on:
                raise RuntimeError(f"write failed: {cmd}")
            await original_send(cmd)
        meter.send_command = send

        self.callbacks = {}
        meter.attach_callback = lambda name, callback=None: self.callbacks.__setitem__(name, callback)

        with mock.patch('asyncio.sleep', new=mock.AsyncMock()):
            await self.t.configure_meter()

    async def press(self, key):
        """Handle one key press, with sent holding only its commands."""
        self.sent.clear()
        self.t.check_keyboard = lambda: key
        try:
            await self.t.process_keyboard_input()
        finally:
            del self.t.check_keyboard

    def screen(self) -> str:
        """The live display as plain text."""
        self.t.terminal = io.StringIO()
        self.t.display_readings()
        return main.ESCAPE_SEQUENCE.sub('', self.t.terminal.getvalue())


class TerminalTestCase(unittest.TestCase):
    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.h = TerminalHarness()
        self.run_async(self.h.setup())
        self.t = self.h.t

    def tearDown(self):
        self.loop.close()
        asyncio.set_event_loop(None)

    def run_async(self, coro):
        return self.loop.run_until_complete(coro)

    def press(self, *keys):
        """Press keys in order; h.sent then holds the last one's commands."""
        for key in keys:
            self.run_async(self.h.press(key))
        return self.h.sent

    def line(self, channel: str) -> str:
        """The screen line of 'CH1' or 'CH2'."""
        return next(l for l in self.h.screen().splitlines() if f'{channel} ' in l and '│' in l)


class AutoSamplingTests(TerminalTestCase):
    def test_startup_is_dc_defaults(self):
        self.assertEqual(self.h.sent.count('SAMPLING:RATE 0'), 1)
        self.assertEqual(self.h.sent.count('SAMPLING:DEPTH 0'), 1)

    def test_ac_switches_to_4000_256(self):
        self.assertEqual(self.press('2'), ['CH2:ANALYSIS RMS', 'SAMPLING:RATE 5', 'SAMPLING:DEPTH 3'])

    def test_last_ac_off_returns_to_dc_defaults(self):
        self.assertEqual(self.press('2', '2'), ['CH2:ANALYSIS MEAN', 'SAMPLING:RATE 0', 'SAMPLING:DEPTH 0'])

    def test_second_channel_ac_sends_no_sampling(self):
        self.assertEqual(self.press('2', '1'), ['CH1:ANALYSIS RMS'])

    def test_mode_switch_leaves_ac(self):
        sent = self.press('1', 'M')  # Current AC, then Resistance
        self.assertEqual(sent[-2:], ['SAMPLING:RATE 0', 'SAMPLING:DEPTH 0'])

    def test_mode_switch_keeps_ac_while_ch2_is_ac(self):
        sent = self.press('2', '1', 'M')
        self.assertFalse([c for c in sent if c.startswith('SAMPLING:')])

    def test_manual_rate_stays(self):
        self.press('R')
        self.assertFalse(self.t.rate_auto)
        self.assertEqual(self.press('2'), ['CH2:ANALYSIS RMS', 'SAMPLING:DEPTH 3'])
        self.assertEqual(self.t.current_rate_idx, 1)

    def test_reconnect_keeps_ac_sampling(self):
        self.press('2')
        self.h.sent.clear()
        with mock.patch('asyncio.sleep', new=mock.AsyncMock()):
            self.run_async(self.t.configure_meter())
        self.assertIn('SAMPLING:RATE 5', self.h.sent)
        self.assertIn('SAMPLING:DEPTH 3', self.h.sent)

    def test_samples_blocked_during_sampling_change(self):
        for key in ('2', 'R'):
            self.h.accepting_at_sampling.clear()
            self.press(key)
            self.assertTrue(self.h.accepting_at_sampling, key)
            self.assertEqual(set(self.h.accepting_at_sampling), {(False, False)}, key)
            self.assertEqual(self.t.accepting, {'ch1': True, 'ch2': True}, key)

    def test_reconfiguring_nests(self):
        async def nested():
            async with self.t._reconfiguring('ch1'):
                async with self.t._reconfiguring('ch1', 'ch2'):
                    pass
                self.assertFalse(self.t.accepting['ch1'])
                self.assertTrue(self.t.accepting['ch2'])
        self.run_async(nested())
        self.assertEqual(self.t.accepting, {'ch1': True, 'ch2': True})

    def test_screen_marks_auto(self):
        self.assertIn('Rate: 125 Hz auto', self.h.screen())
        self.press('R')
        screen = self.h.screen()
        self.assertIn('Rate: 250 Hz', screen)
        self.assertNotIn('Rate: 250 Hz auto', screen)


class LinearRangeTests(TerminalTestCase):
    def test_linear_bounds(self):
        ch2 = self.t.ch2_mode
        for limit, analysis, expected in ((60.0, 'MEAN', (-64.1, 101.0)), (60.0, 'RMS', (-45.33, 45.33)),
                                          (600.0, 'MEAN', (-919.2, 1447.0)), (600.0, 'RMS', (-649.97, 649.97))):
            ch2['analysis'] = analysis
            bounds = self.t._linear_bounds(ch2, limit)
            for got, want in zip(bounds, expected):
                self.assertAlmostEqual(got, want, places=2, msg=(limit, analysis))
        self.assertIsNone(self.t._linear_bounds(self.t.ch1_modes[0], 10.0))

    def test_dc_negative_limit(self):
        self.t.ch2_value = -65.0
        self.assertIn('-OVLD', self.line('CH2'))
        self.assertEqual(self.t._overload_hint(), "CH2 overload: press V for a higher range")

    def test_dc_just_inside(self):
        self.t.ch2_value = -64.0
        self.assertIn('-64.0000', self.line('CH2'))

    def test_dc_positive_unchanged(self):
        self.t.ch2_value = 79.0
        self.assertIn('79.0000', self.line('CH2'))
        self.t.ch2_value = 79.3  # The 1.32 x rule still decides: 79.2 V
        self.assertIn('OVLD', self.line('CH2'))

    def test_ac_60v_overload(self):
        self.press('2')
        self.t.ch2_value = 46.0
        self.assertIn('OVLD', self.line('CH2'))
        self.assertNotIn('-OVLD', self.line('CH2'))
        self.assertEqual(self.t._overload_hint(), "CH2 overload: press V for a higher range")

    def test_ac_inside(self):
        self.press('2')
        self.t.ch2_value = 45.0
        self.assertIn('45.0000', self.line('CH2'))

    def test_dc_unchanged(self):
        self.t.ch2_value = 55.0
        self.assertIn('55.0000', self.line('CH2'))
        self.assertIsNone(self.t._overload_hint())

    def test_resistance_unchanged(self):
        self.press('M')  # Resistance, 10 kOhm
        self.t.ch1_value = -1000.0
        line = self.line('CH1')
        self.assertIn('OVLD', line)
        self.assertNotIn('-OVLD', line)
        self.assertIsNone(self.t._overload_hint())

    def test_csv_flags(self):
        self.assertIn(',CH1_Flag,CH2_Flag,', main.CSV_HEADER)
        self.t.logging_enabled = True
        self.t.log_file = io.StringIO()
        self.press('2')
        self.h.callbacks['CH2:VALUE'](self.h.meter, 46.0)
        self.h.callbacks['CH1:VALUE'](self.h.meter, 0.5)
        self.assertTrue(self.t.log_file.getvalue().endswith(',,OVLD,10A,60V\n'), self.t.log_file.getvalue())

    def test_csv_ranges(self):
        # Without them, the noise floors were the only way to tell 60 V from 600 V
        self.assertTrue(main.CSV_HEADER.endswith(',CH1_Flag,CH2_Flag,CH1_Range,CH2_Range\n'))
        self.t.logging_enabled = True
        self.t.log_file = io.StringIO()
        self.press('V')  # 600 V
        self.press('M', 'M')  # Diode: a single range
        self.h.callbacks['CH2:VALUE'](self.h.meter, 1.0)
        self.h.callbacks['CH1:VALUE'](self.h.meter, 0.5)
        self.press('m')  # Resistance, 10 kOhm
        self.h.callbacks['CH1:VALUE'](self.h.meter, 1000.0)
        rows = self.t.log_file.getvalue().splitlines()
        self.assertEqual([r.split(',')[-2:] for r in rows], [['1.2V', '600V'], ['10kΩ', '600V']])


class FailedWriteTests(TerminalTestCase):
    """A failed write leaves the client showing (and logging) what the meter
    still has, and both channels accepting samples again."""

    def press_failing(self, key, command):
        self.h.fail_on = command
        with self.assertRaises(RuntimeError):
            self.press(key)
        self.h.fail_on = None
        self.assertEqual(self.t.accepting, {'ch1': True, 'ch2': True})

    def test_failed_analysis_write_keeps_dc(self):
        self.press_failing('2', 'CH2:ANALYSIS RMS')
        self.assertEqual(self.t.ch2_mode['analysis'], 'MEAN')
        self.assertEqual(self.t.ch2_label, 'Voltage')
        self.assertEqual((self.t.current_rate_idx, self.t.current_depth_idx), (0, 0))

    def test_failed_rate_write_keeps_rate_and_is_retried(self):
        self.press_failing('2', 'SAMPLING:RATE 5')
        self.assertEqual(self.t.ch2_mode['analysis'], 'RMS')  # That write went through
        self.assertEqual((self.t.current_rate_idx, self.t.current_depth_idx), (0, 0))
        self.assertIn('Rate: 125 Hz auto', self.h.screen())
        # AC at 125 Hz reads far too low: the main loop retries the change
        self.h.fail_on = 'SAMPLING:RATE 5'
        self.run_async(self.t._resync_sampling(now=100.0))  # Fails again: no exception, a warning
        self.assertIn('4000 Hz', self.t.status_message)
        self.h.fail_on = None
        self.h.sent.clear()
        self.run_async(self.t._resync_sampling(now=101.0))  # Too soon to retry
        self.assertEqual(self.h.sent, [])
        self.run_async(self.t._resync_sampling(now=100.0 + main.SAMPLING_RETRY))
        self.assertEqual(self.h.sent, ['SAMPLING:RATE 5', 'SAMPLING:DEPTH 3'])
        self.assertEqual((self.t.current_rate_idx, self.t.current_depth_idx), (5, 3))
        self.assertEqual(self.t.status_message, '')
        self.h.sent.clear()
        self.run_async(self.t._resync_sampling(now=1000.0))  # In sync: nothing to send
        self.assertEqual(self.h.sent, [])

    def test_failed_mode_write_keeps_mode(self):
        self.press_failing('M', 'SHARED RESISTANCE')
        self.assertEqual(self.t.current_ch1_mode, 0)
        self.assertEqual(self.t.ch1_label, 'Current')

    def test_failed_depth_write_keeps_depth(self):
        self.press_failing('2', 'SAMPLING:DEPTH 3')
        self.assertEqual((self.t.current_rate_idx, self.t.current_depth_idx), (5, 0))

    def test_failed_manual_rate_write(self):
        self.press_failing('R', 'SAMPLING:RATE 1')
        self.assertEqual(self.t.current_rate_idx, 0)
        self.assertTrue(self.t.rate_auto)

    def test_failed_manual_depth_write(self):
        self.press_failing('D', 'SAMPLING:DEPTH 1')
        self.assertEqual(self.t.current_depth_idx, 0)
        self.assertTrue(self.t.depth_auto)

    def test_failed_range_writes(self):
        self.press_failing('V', 'CH2:RANGE_I 1')
        self.assertEqual(self.t.current_voltage_range_idx, 0)
        self.press('M')  # Resistance, 10 kOhm (range index 1)
        self.press_failing('S', 'CH1:RANGE_I 2')
        self.assertEqual(self.t.ch1_modes[1]['range'], 1)

    def test_mode_switch_failing_halfway_restores_the_old_mode(self):
        # Current -> Resistance: SHARED and MAPPING went through, RANGE_I
        # failed. The meter must go back to Current, which the client shows.
        self.press_failing('M', 'CH1:RANGE_I 1')
        self.assertEqual(self.t.current_ch1_mode, 0)
        self.assertEqual(self.h.sent[-3:], ['CH1:MAPPING CURRENT', 'CH1:RANGE_I 0', 'CH1:ANALYSIS MEAN'])


class BeepTests(TerminalTestCase):
    def test_diode_beeps_only_for_a_short(self):
        self.press('M', 'M')  # Diode
        self.assertEqual(self.t.ch1_label, 'Diode')
        beeps = []
        self.t.beep = lambda: beeps.append(self.t.ch1_value)
        for value in (0.05, -0.01, -0.5, 0.6):
            self.h.callbacks['CH1:VALUE'](self.h.meter, value)
        # -0.5 V is an external voltage (OVLD), 0.6 V a diode drop
        self.assertEqual(beeps, [0.05, -0.01])


class WindowsConsoleTests(unittest.TestCase):
    def test_escape_codes_switched_on(self):
        kernel32 = mock.Mock()
        kernel32.GetStdHandle.return_value = 7
        kernel32.GetConsoleMode.return_value = 1
        with mock.patch.object(main.os, 'name', 'nt'), \
                mock.patch('ctypes.windll', mock.Mock(kernel32=kernel32), create=True):
            main.enable_windows_escape_codes()
        kernel32.GetStdHandle.assert_called_once_with(-11)
        handle, mode = kernel32.SetConsoleMode.call_args.args
        self.assertEqual((handle, mode & 0x0004), (7, 0x0004))

    def test_nothing_happens_elsewhere(self):
        with mock.patch('ctypes.windll', create=True) as windll:
            main.enable_windows_escape_codes()
        self.assertFalse(windll.mock_calls)


if __name__ == '__main__':
    unittest.main()
