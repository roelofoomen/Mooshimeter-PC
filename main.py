#!/usr/bin/env python
"""
Mooshimeter Terminal Interface - Interactive DMM with BLE support

Copyright (C) 2026 Mooshimeter Terminal Interface Contributors

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.

Based on the original Mooshimeter Python API:
https://github.com/mooshim/Mooshimeter-PythonAPI
Original Copyright (C) 2015 Mooshim Engineering LLC

---

NEW FILE - Complete rewrite for terminal-based interface.

Changes from original:
- New terminal UI with ANSI colors and live display
- Non-blocking keyboard input (msvcrt/termios)
- Real-time measurement display at 10Hz
- Interactive controls for all settings
- CSV data logging with rate/depth tracking
- Resistance ranging support
- Diode mode with continuity beep
- Cross-platform compatibility (Windows/Linux/macOS)
"""
import asyncio
import contextlib
import io
import os
import sys
import time
import platform
import argparse
import math
import re
from typing import Optional

# Force unbuffered output for Git Bash compatibility
sys.stdout.reconfigure(line_buffering=True) if hasattr(sys.stdout, 'reconfigure') else None

# ANSI color codes
class Colors:
    CYAN = '\033[96m'
    GREEN = '\033[92m'
    YELLOW = '\033[93m'
    RED = '\033[91m'
    MAGENTA = '\033[95m'
    BOLD = '\033[1m'
    DIM = '\033[2m'
    RESET = '\033[0m'

from src.ble_adapter import BLEAdapter
from src.mooshimeter import Mooshimeter, MooshimeterUUIDs


def plausible(value) -> bool:
    """False for values that come from mis-aligned parses, not measurements:
    NaN/inf, denormals and absurdly large numbers."""
    return (value is not None and math.isfinite(value)
            and not (0 < abs(value) < 1e-30) and abs(value) < 1e15)


# Seconds between RSSI reads, as in the official apps' live signal display
RSSI_INTERVAL = 2.0

# Terminal escape sequences: CSI (ESC [ ... final byte), SS3 (ESC O x) or a
# lone ESC
ESCAPE_SEQUENCE = re.compile(r'\x1b(?:\[[0-?]*[ -/]*[@-~]|O.|.)?', re.DOTALL)
# The start of an escape sequence at the end of a read, cut off by the
# read's size limit
PARTIAL_ESCAPE = re.compile(r'\x1b(?:\[[0-?]*[ -/]*|O)?\Z')

# BLE connect timeout for reconnect attempts. Connecting normally takes about
# a second; at the edge of range a failing connect would otherwise hang for
# the 30 s first-connect timeout before the next scan. (The first connect
# keeps 30 s: service discovery on Windows can be slow.)
RECONNECT_TIMEOUT = 10.0

# Seconds a status line message stays up unless it's shown again
STATUS_SECONDS = 10.0

# Implausible values in a row after which a channel shows '---' instead of
# its last good reading
REJECTS_BEFORE_BLANK = 3

# A resistance below this multiple of the range limit (i.e. -5 %) is no
# reading: an external voltage drives the probes (as MooshRevolt treats it)
NEGATIVE_OVERLOAD = -0.05

# A reading counts as out of range above this multiple of the range limit
OVER_RANGE_FACTOR = 1.32

# Automatic sampling as (rate index, depth index): 4000 Hz / 256 while a
# channel measures AC, as the official apps do (at 125 Hz the ADC's sinc
# filter leaves 43 % of a 50 Hz signal), otherwise 125 Hz / 32
AC_SAMPLING = (5, 3)
DC_SAMPLING = (0, 0)
# Seconds between retries of an automatic rate/depth change that failed: AC
# at 125 Hz reads far too low (the sinc filter passes ~43 % at 50 Hz)
SAMPLING_RETRY = 2.0

# CSV log columns; the flags are each channel's _reading_state, the ranges
# its selected range label (empty for a mode without ranges)
CSV_HEADER = ("Sample,Timestamp,Rate_Hz,Depth_samples,CH1_Mode,CH1_Value,CH1_Unit,"
              "CH2_Mode,CH2_Value,CH2_Unit,CH1_Flag,CH2_Flag,CH1_Range,CH2_Range\n")


def si_prefix(limit: float):
    """(prefix, factor) for showing a range with this full-scale value: 'k' for 10kΩ."""
    for factor, prefix in ((1e6, 'M'), (1e3, 'k')):
        if limit >= factor:
            return prefix, factor
    return '', 1.0


def format_range(limit: float, unit: str) -> str:
    """Range label like '10kΩ' or '600V' from a full-scale value."""
    prefix, factor = si_prefix(limit)
    return f"{limit / factor:g}{prefix}{unit}"


class MooshimeterTerminal:
    """Terminal interface for Mooshimeter DMM."""
    
    def __init__(self, verbose=False):
        """Initialize terminal interface."""
        self.mooshimeter: Optional[Mooshimeter] = None
        self.running = False
        self.display_initialized = False
        self.pending_keys = []  # Keys read from the terminal but not yet handled
        self.terminal = sys.stdout  # The live display's output, see display_readings
        self.status_message = ""  # Shown on the status line inside the live display
        self._sampling_retry_at = 0.0  # See _resync_sampling
        self.status_tag = None  # Who set status_message, so only they clear it
        self.status_expires = 0.0
        self.sample_count = 0
        self.verbose_mode = verbose  # Can be set via --verbose flag
        
        # Setup non-blocking keyboard input
        self._setup_keyboard()
        
        # Current settings
        self.current_rate_idx = 0
        self.current_depth_idx = 0  # Start with 32 samples for fast updates
        # Rate values: 125 Hz to 8000 Hz (device maximum)
        self.rate_options = [
            (0, "125"), (1, "250"), (2, "500"), (3, "1000"), 
            (4, "2000"), (5, "4000"), (6, "8000")
        ]
        self.depth_options = [(0, "32"), (1, "64"), (2, "128"), (3, "256")]
        # Rate and depth follow AC/DC (AC_SAMPLING, DC_SAMPLING) until R or D
        # sets them by hand
        self.rate_auto = True
        self.depth_auto = True
        
        # Measurement modes for CH1. 'mapping' and 'shared' name config tree
        # nodes (CH1:MAPPING:<mapping>, SHARED:<shared>); their chooser indexes
        # and range lists are read from the meter's tree in configure_meter.
        # 'range' is the selected index into that list; modes without it have
        # no range label or over-range check. Likewise 'analysis' is the
        # selected ANALYSIS child, MEAN (DC) or RMS (AC), toggled with 1/2;
        # modes without it always measure MEAN.
        self.ch1_modes = [
            {'name': 'Current', 'unit': 'A', 'mapping': 'CURRENT', 'range': 0, 'analysis': 'MEAN'},
            # With open probes the meter reports a clipped value from 1.255x the
            # range (1kΩ: 1255.08, 1MΩ: 1.264M), below the general 1.32x cutoff,
            # so resistance uses 1.1x (the official apps' autorange-up point).
            # Over-range shows OVLD on every range: a meter can't tell an open
            # circuit from a value above the range. 'unsigned' modes have no
            # meaningful sign when overloaded (open probes on 10kΩ read -5.6e14).
            {'name': 'Resistance', 'unit': 'Ω', 'mapping': 'SHARED', 'shared': 'RESISTANCE',
             'range': 1, 'over_factor': 1.1, 'unsigned': True},  # Start on 10kΩ
            # Diode has a single range (1.2 V); setting it explicitly keeps the meter
            # from staying on a resistance range index that DIODE doesn't have
            {'name': 'Diode', 'unit': 'V', 'mapping': 'SHARED', 'shared': 'DIODE', 'range': 0,
             'unsigned': True, 'beep': True},
        ]
        self.current_ch1_mode = 0
        # Per channel ('ch1'/'ch2'): open _reconfiguring blocks, see accepting
        self._reconfig_depth = {'ch1': 0, 'ch2': 0}
        # CH2 always measures voltage; 'analysis' as in ch1_modes.
        # 'linear_limits' maps a range's full scale to the (negative, positive)
        # input in volts where the ADC leaves its linear range: ADS1292
        # equation 5 with COMMON at 1.21 V, AVDD 3.0 V and gain 1 gives -1.01 V
        # to +1.59 V at the ADC, times the divider (63.5, 910.09). Readings
        # beyond them aren't guaranteed. CH1 needs none: Current's limit
        # (about -29 A) lies beyond the 1.32 x rule.
        self.ch2_mode = {'name': 'Voltage', 'unit': 'V', 'analysis': 'MEAN',
                         'linear_limits': {60.0: (-64.1, 101.0), 600.0: (-919.2, 1447.0)}}
        
        # CH2 voltage ranges as (label, limit), read from the tree in configure_meter
        self.ch2_ranges = []
        self.current_voltage_range_idx = 0  # Start on the lowest range (60V)
        
        # Measurement values
        self.ch1_value = None
        self.ch1_rejected = 0  # Implausible values in a row, see REJECTS_BEFORE_BLANK
        
        self.ch2_value = None
        self.ch2_rejected = 0
        
        self.rssi = -100  # Signal strength
        self.rssi_task = None  # Background RSSI read, see _refresh_rssi
        self.last_connect_error = ""  # Why the last scan_and_connect failed
        
        # Data logging
        self.logging_enabled = False
        self.log_file = None
        self.log_filename = None
        self.log_sample_number = 0  # Counter for logged samples
        
        # Continuity beep state
        self.last_beep_time = 0
        self.beep_threshold = 0.1  # Below this the probes are shorted (same as the official apps)
    
    def _setup_keyboard(self):
        """Setup non-blocking keyboard input based on platform."""
        self.keyboard_method = None
        
        self.old_terminal_settings = None
        try:
            # Try Unix/Linux first (termios)
            import select
            import tty
            import termios
            if not sys.stdin.isatty():
                print("No terminal on stdin: keyboard controls disabled, press Ctrl-C to quit")
                return
            try:
                self.old_terminal_settings = termios.tcgetattr(sys.stdin)
                tty.setcbreak(sys.stdin.fileno())
            except (termios.error, OSError) as e:
                print(f"Could not set up keyboard input ({e}): keyboard controls disabled, press Ctrl-C to quit")
                return
            self.keyboard_method = 'termios'
            if self.verbose_mode:
                print(f"[DEBUG] Using termios for keyboard input")
                sys.stdout.flush()
        except (ImportError, AttributeError):
            # Windows - use msvcrt
            try:
                import msvcrt
                self.keyboard_method = 'msvcrt'
                if self.verbose_mode:
                    print(f"[DEBUG] Using msvcrt for keyboard input")
                    sys.stdout.flush()
            except ImportError:
                if self.verbose_mode:
                    print(f"[DEBUG] No keyboard input method available")
                    sys.stdout.flush()
    
    def _restore_keyboard(self):
        """Restore terminal settings on exit."""
        if self.keyboard_method == 'termios':
            try:
                import termios
                termios.tcsetattr(sys.stdin, termios.TCSADRAIN, self.old_terminal_settings)
            except Exception:
                pass
    
    def check_keyboard(self):
        """Non-blocking keyboard check. Returns key character or None."""
        try:
            if self.keyboard_method == 'termios':
                # Unix/Linux/Mac
                import os
                import select
                # Read raw bytes from the fd: sys.stdin.read(1) would pull
                # several keys into Python's buffer where select() can't see
                # them, so fast keypresses got stuck or lost.
                if not self.pending_keys and select.select([sys.stdin], [], [], 0)[0]:
                    data = os.read(sys.stdin.fileno(), 64).decode('utf-8', errors='ignore')
                    # A held key can fill a read and cut a sequence in two:
                    # read its rest, already waiting, before stripping
                    while PARTIAL_ESCAPE.search(data) and select.select([sys.stdin], [], [], 0)[0]:
                        data += os.read(sys.stdin.fileno(), 64).decode('utf-8', errors='ignore')
                    # Arrow and function keys arrive as escape sequences (e.g.
                    # ESC [ D for left arrow); drop them so their letters
                    # aren't read as commands (D = depth up)
                    self.pending_keys.extend(ESCAPE_SEQUENCE.sub('', data))
                if self.pending_keys:
                    return self.pending_keys.pop(0)
            elif self.keyboard_method == 'msvcrt':
                # Windows (cmd.exe/PowerShell)
                import msvcrt
                if msvcrt.kbhit():
                    ch = msvcrt.getch()
                    if ch in (b'\x00', b'\xe0'):
                        # Arrow/function key: prefix byte + scan code. Discard
                        # the scan code so it isn't read as a letter command.
                        msvcrt.getch()
                        return None
                    return ch.decode('utf-8', errors='ignore')
        except Exception as e:
            if self.verbose_mode:
                print(f"\n[DEBUG] Keyboard check error: {e}")
                sys.stdout.flush()
        return None
    
    def beep(self):
        """Play a short beep sound (cross-platform)."""
        current_time = time.time()
        # Limit beep frequency to once per 0.3 seconds (not annoying)
        if current_time - self.last_beep_time < 0.3:
            return
        
        self.last_beep_time = current_time
        
        try:
            if platform.system() == 'Windows':
                # Windows: use winsound for a pleasant tone
                import winsound
                # 2000 Hz for 100ms - high pitched but short
                winsound.Beep(2000, 100)
            else:
                # Linux/Mac: use terminal bell
                sys.stdout.write('\a')
                sys.stdout.flush()
        except Exception:
            # Fallback to terminal bell
            sys.stdout.write('\a')
            sys.stdout.flush()
    

    
    def notify(self, message: str, color: str = Colors.YELLOW, echo: bool = True, tag: Optional[str] = None):
        """Show a message on the status line of the live display.

        Printing directly would scroll the terminal and break the in-place
        redraw, so non-verbose mode shows it inside the display instead.
        In verbose mode (or before the display starts) it is also printed.
        The message disappears after STATUS_SECONDS unless shown again; a
        tag lets its sender clear it early with clear_status(tag).
        """
        self.status_message = f"{color}{message}{Colors.RESET}"
        self.status_tag = tag
        self.status_expires = time.time() + STATUS_SECONDS
        if echo and (self.verbose_mode or not self.display_initialized):
            print(f"\n{color}{message}{Colors.RESET}")
    
    def clear_status(self, tag: str):
        """Clear the status line, but only if it still shows tag's message."""
        if self.status_tag == tag:
            self.status_message = ""
            self.status_tag = None
    
    @staticmethod
    def _mode_node(mode) -> str:
        """Config tree node a CH1 mode's ranges live under."""
        return f"SHARED:{mode['shared']}" if 'shared' in mode else f"CH1:MAPPING:{mode['mapping']}"
    
    def _tree_ranges(self, longname: str, unit: str) -> list:
        """(label, limit) for each range child of a config tree node."""
        node = self.mooshimeter.tree.get_node_at_longname(longname)
        return [(format_range(float(c.name), unit), float(c.name)) for c in node.children]
    
    def _mode(self, channel: str):
        """The selected mode of 'ch1' or 'ch2'."""
        return self.ch1_modes[self.current_ch1_mode] if channel == 'ch1' else self.ch2_mode

    def _range(self, channel: str):
        """(label, limit) of the channel's selected range, or None if it has none."""
        if channel == 'ch1':
            mode = self._mode('ch1')
            return mode['ranges'][mode['range']] if 'range' in mode else None
        return self.ch2_ranges[self.current_voltage_range_idx] if self.ch2_ranges else None

    def _range_label(self, channel: str) -> str:
        """The selected range's label, e.g. '600V'; '' for a mode without ranges."""
        selected = self._range(channel)
        return selected[0] if selected else ''

    def _has_higher_range(self, channel: str) -> bool:
        if channel == 'ch1':
            mode = self._mode('ch1')
            return 'range' in mode and mode['range'] < len(mode.get('ranges', [])) - 1
        return self.current_voltage_range_idx < len(self.ch2_ranges) - 1

    @property
    def accepting(self) -> dict:
        """Per channel: False while mode, range or sampling commands are in
        flight (see _reconfiguring), when its samples are dropped."""
        return {channel: not depth for channel, depth in self._reconfig_depth.items()}
    
    @contextlib.asynccontextmanager
    async def _reconfiguring(self, *channels: str):
        """Wrap commands that change channels' mode, range or sampling ('ch1'/'ch2').

        The meter restarts its sample window on each change, so only samples
        already in flight are from the old settings. Show '---' and drop the
        channels' samples until all writes have been acknowledged; otherwise
        an old reading would be shown (and checked) against the new range.
        Blocks nest: a channel accepts samples again when its outermost block
        ends.
        """
        for channel in channels:
            self._reconfig_depth[channel] += 1
            setattr(self, f'{channel}_value', None)
        try:
            yield
        finally:
            for channel in channels:
                self._reconfig_depth[channel] -= 1

    @property
    def sample_rate(self) -> str:
        return f"{self.rate_options[self.current_rate_idx][1]} Hz"

    @property
    def sample_depth(self) -> str:
        return self.depth_options[self.current_depth_idx][1]

    def _any_ac(self) -> bool:
        """Whether CH2 or the selected CH1 mode measures AC."""
        return self._is_ac(self._mode('ch1')) or self._is_ac(self._mode('ch2'))

    def _target_sampling(self):
        """(rate index, depth index) to use: AC_SAMPLING or DC_SAMPLING where
        automatic, the current one where set by hand."""
        rate_idx, depth_idx = AC_SAMPLING if self._any_ac() else DC_SAMPLING
        return (rate_idx if self.rate_auto else self.current_rate_idx,
                depth_idx if self.depth_auto else self.current_depth_idx)

    async def _send_sampling(self, rate_idx: Optional[int] = None, depth_idx: Optional[int] = None):
        """Send a new rate and/or depth index (None: leave it). One ADC samples
        both channels, so both show '---' until the meter has acknowledged.
        Each index is taken over only once its write succeeded, so a failed
        write leaves the display and the log showing what the meter has."""
        if rate_idx is None and depth_idx is None:
            return
        async with self._reconfiguring('ch1', 'ch2'):
            if rate_idx is not None:
                await self.mooshimeter.send_command(f'SAMPLING:RATE {self.rate_options[rate_idx][0]}')
                self.current_rate_idx = rate_idx
            if depth_idx is not None:
                await self.mooshimeter.send_command(f'SAMPLING:DEPTH {self.depth_options[depth_idx][0]}')
                self.current_depth_idx = depth_idx

    async def _sync_sampling(self):
        """Move automatic rate/depth to match AC/DC, sending only what changed."""
        rate_idx, depth_idx = self._target_sampling()
        await self._send_sampling(rate_idx if rate_idx != self.current_rate_idx else None,
                                  depth_idx if depth_idx != self.current_depth_idx else None)
    
    async def _resync_sampling(self, now: float):
        """Retry, at most every SAMPLING_RETRY seconds, an automatic rate or
        depth change that failed (e.g. after switching to AC), with a warning
        while it keeps failing. Called from the main loop."""
        if self._target_sampling() == (self.current_rate_idx, self.current_depth_idx):
            self.clear_status('sampling')
            return
        if now < self._sampling_retry_at:
            return
        self._sampling_retry_at = now + SAMPLING_RETRY
        rate_idx, depth_idx = self._target_sampling()
        try:
            await self._sync_sampling()
        except Exception as e:
            self.notify(f"Could not set {self.rate_options[rate_idx][1]} Hz / {self.depth_options[depth_idx][1]}"
                        f" samples ({e}); retrying", Colors.RED, echo=False, tag='sampling')
        else:
            self.clear_status('sampling')

    async def _apply_ch1_mode(self, index: Optional[int] = None):
        """Send the commands for CH1 mode index (default: the current one),
        and select it once the meter has acknowledged them."""
        if index is None:
            index = self.current_ch1_mode
        send = self.mooshimeter.send_command

        async def send_mode(mode):
            if 'shared' in mode:
                await send(f"SHARED {mode['shared']}")
            await send(f"CH1:MAPPING {mode['mapping']}")
            if 'range' in mode:
                await send(f'CH1:RANGE_I {mode["range"]}')
            await send(f"CH1:ANALYSIS {mode.get('analysis', 'MEAN')}")

        # Reconfigure while sampling, like the official apps: stopping and
        # restarting sampling made the meter take 2-3 s to send a reading,
        # versus 0.5 s without
        async with self._reconfiguring('ch1'):
            try:
                await send_mode(self.ch1_modes[index])
            except Exception:
                # Some commands may have gone through: put the meter back in
                # the mode the client still shows (if the link is down, the
                # reconnect does that instead)
                if index != self.current_ch1_mode:
                    with contextlib.suppress(Exception):
                        await send_mode(self.ch1_modes[self.current_ch1_mode])
                raise
            self.current_ch1_mode = index
            await self._sync_sampling()
    
    # Labels and units follow the selected mode, which a key changes only
    # once the meter has acknowledged it (meanwhile the reading shows '---')
    @staticmethod
    def _is_ac(mode) -> bool:
        """Whether the mode measures RMS (AC) rather than MEAN (DC)."""
        return mode.get('analysis') == 'RMS'

    @classmethod
    def _label(cls, mode) -> str:
        """Mode label, e.g. 'Voltage AC' while the mode measures RMS."""
        return f"{mode['name']} AC" if cls._is_ac(mode) else mode['name']

    @property
    def ch1_label(self) -> str:
        return self._label(self.ch1_modes[self.current_ch1_mode])

    @property
    def ch1_unit(self) -> str:
        return self.ch1_modes[self.current_ch1_mode]['unit']

    @property
    def ch2_label(self) -> str:
        return self._label(self.ch2_mode)

    @property
    def ch2_unit(self) -> str:
        return self.ch2_mode['unit']

    async def _toggle_ac(self, channel: str, mode):
        """Switch a mode that has 'analysis' between MEAN (DC) and RMS (AC),
        once the meter has acknowledged it."""
        analysis = 'MEAN' if mode['analysis'] == 'RMS' else 'RMS'
        async with self._reconfiguring(channel):
            await self.mooshimeter.send_command(f"{channel.upper()}:ANALYSIS {analysis}")
            mode['analysis'] = analysis
            await self._sync_sampling()

    async def _reconnect(self, status) -> bool:
        """One reconnect attempt; True if connected and configured again.

        The attempt runs as a task, since a scan plus connect can take over
        10 seconds. Meanwhile the display keeps showing status() (so the
        time since the link went down keeps counting) and Q quits.
        """
        attempt = asyncio.create_task(self._reconnect_attempt())
        last_draw = 0.0
        echo = True
        try:
            while not attempt.done():
                if time.time() - last_draw >= 1.0:
                    last_draw = time.time()
                    self.notify(status(), tag='reconnect', echo=echo)
                    echo = False  # In verbose mode, print the status once per attempt
                    self.display_readings()
                if self.check_keyboard() in ('q', 'Q'):
                    self.running = False
                    return False
                await asyncio.sleep(0.1)
            return attempt.result()
        finally:
            # On Q, or when this wait is cancelled (Ctrl-C): stop the attempt
            # too. It redirects stdout and could still connect a new meter.
            if not attempt.done():
                attempt.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await attempt
    
    async def _reconnect_attempt(self) -> bool:
        # Outside verbose mode, hide the scan/connect output: it would scroll
        # the live display, which shows the reconnect status instead
        quiet = contextlib.nullcontext() if self.verbose_mode else contextlib.redirect_stdout(io.StringIO())
        try:
            with quiet:
                address = self.mooshimeter.peripheral.address
                await self.mooshimeter.disconnect()
                await asyncio.sleep(2)  # Let the meter start advertising again
                if not await self.scan_and_connect(connect_timeout=RECONNECT_TIMEOUT, address=address):
                    return False
                await self.configure_meter()
            return True
        except Exception as e:
            self.last_connect_error = str(e)
            # Drop the link so the next pass retries: if setup failed while
            # still connected, the meter would otherwise stay unconfigured
            await self.mooshimeter.disconnect()
            await asyncio.sleep(2)
            return False
    
    async def _refresh_rssi(self):
        """Read RSSI from the connected meter (run as a background task)."""
        try:
            self.rssi = await self.mooshimeter.peripheral.update_rssi()
            if self.verbose_mode:
                print(f"\n[DEBUG] RSSI updated: {self.rssi} dBm")
        except Exception as e:
            if self.verbose_mode:
                print(f"\n[DEBUG] RSSI update error: {e}")
    
    async def process_keyboard_input(self):
        """Process keyboard commands."""
        key = self.check_keyboard()
        if key:
            
            # Upper case cycles up, lower case down
            step = 1 if key.isupper() else -1
            
            if key in ('R', 'r'):
                # Cycle sample rate; from now on it's manual
                await self._send_sampling(rate_idx=(self.current_rate_idx + step) % len(self.rate_options))
                self.rate_auto = False
            
            elif key in ('D', 'd'):
                # Cycle sample depth; from now on it's manual
                await self._send_sampling(depth_idx=(self.current_depth_idx + step) % len(self.depth_options))
                self.depth_auto = False
            
            elif key in ('M', 'm'):
                # Cycle CH1 mode
                await self._apply_ch1_mode((self.current_ch1_mode + step) % len(self.ch1_modes))
            
            elif key in ('S', 's'):
                # Cycle CH1 range
                mode = self.ch1_modes[self.current_ch1_mode]
                if len(mode.get('ranges', [])) > 1:
                    new_range = (mode['range'] + step) % len(mode['ranges'])
                    async with self._reconfiguring('ch1'):
                        await self.mooshimeter.send_command(f'CH1:RANGE_I {new_range}')
                        mode['range'] = new_range
            
            elif key in ('V', 'v'):
                # Cycle CH2 voltage range
                new_range = (self.current_voltage_range_idx + step) % len(self.ch2_ranges)
                async with self._reconfiguring('ch2'):
                    await self.mooshimeter.send_command(f'CH2:RANGE_I {new_range}')
                    self.current_voltage_range_idx = new_range
            
            elif key == '1':
                # CH1 AC/DC, in modes that can measure AC
                mode = self.ch1_modes[self.current_ch1_mode]
                if 'analysis' in mode:
                    await self._toggle_ac('ch1', mode)
                else:
                    ac_modes = ', '.join(m['name'] for m in self.ch1_modes if 'analysis' in m)
                    self.notify(f"{mode['name']} has no AC: AC is for {ac_modes}")

            elif key == '2':
                # CH2 AC/DC
                await self._toggle_ac('ch2', self.ch2_mode)

            elif key == 'L':
                # Start logging
                if not self.logging_enabled:
                    import datetime
                    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                    self.log_filename = f"mooshimeter_log_{timestamp}.csv"
                    try:
                        self.log_file = open(self.log_filename, 'w', encoding='utf-8', newline='')
                        # Write CSV column headers with rate/depth as columns
                        # Mode and unit go in every row: M/m can switch CH1 while logging
                        self.log_file.write(CSV_HEADER)
                        self.log_file.flush()
                        self.log_sample_number = 0
                        self.logging_enabled = True
                    except Exception as e:
                        if self.log_file:
                            try:
                                self.log_file.close()
                            except Exception:
                                pass
                        self.notify(f"Could not start logging to {self.log_filename}: {e}", Colors.RED)
                        self.log_file = None
                        self.log_filename = None
                        
            elif key == 'l':
                # Stop logging
                if self.logging_enabled:
                    try:
                        if self.log_file:
                            self.log_file.close()
                        self.logging_enabled = False
                        self.log_filename = None
                        self.log_file = None
                    except Exception as e:
                        pass  # Silently handle errors
            
            elif key == 'q' or key == 'Q':
                # Quit
                self.running = False
                # Stop logging if active
                if self.logging_enabled and self.log_file:
                    try:
                        self.log_file.close()
                    except:
                        pass
                print(f"{Colors.YELLOW}Exiting...{Colors.RESET}")
    
    async def scan_and_connect(self, timeout: float = 5.0, connect_timeout: float = 30.0,
                               address: Optional[str] = None) -> bool:
        """
        Scan for Mooshimeter and connect to strongest signal.
        
        Args:
            timeout: Scan timeout in seconds
            connect_timeout: BLE connect timeout in seconds
            address: Connect only to the meter with this address (a reconnect
                must not continue the display and log with another meter)
            
        Returns:
            True if connected successfully
        """
        print(f"Scanning for BLE devices for {timeout} seconds...")
        sys.stdout.flush()
        
        # Scan for devices with Mooshimeter service. The first scan sometimes
        # misses the meter (e.g. right after another BLE session), so retry once.
        for attempt in range(2):
            peripherals = await BLEAdapter.scan(
                duration=timeout,
                service_uuids=[MooshimeterUUIDs.METER_SERVICE]
            )
            if peripherals:
                break
            if attempt == 0:
                print("Nothing found, scanning again...")
        
        print(f"Found {len(peripherals)} device(s)")
        sys.stdout.flush()
        if address is not None:
            peripherals = [p for p in peripherals if p.address == address]
        
        if not peripherals:
            self.last_connect_error = f"meter {address} not found" if address else "meter not found"
            print("No Mooshimeter devices found!")
            sys.stdout.flush()
            return False
        
        print(f"\nFound {len(peripherals)} Mooshimeter(s):")
        for i, p in enumerate(peripherals, 1):
            print(f"  {i}. {p}")
        sys.stdout.flush()
        
        # Connect to the one with strongest signal (highest RSSI)
        peripheral = max(peripherals, key=lambda p: p.rssi)
        print(f"\nConnecting to {peripheral.name} ({peripheral.address})...")
        
        self.rssi = peripheral.rssi
        self.mooshimeter = Mooshimeter(peripheral)
        self.mooshimeter.verbose = self.verbose_mode  # Enable verbose mode in mooshimeter
        # The meter object sends the keep-alive itself; report failures here
        self.mooshimeter.on_keepalive_error = lambda e: self.notify(f"Keep-alive failed: {e}", Colors.RED)
        # Connect, load the configuration tree and unlock the meter
        try:
            await self.mooshimeter.connect(timeout=connect_timeout)
            await self.mooshimeter.load_tree()
            await self.mooshimeter.unlock()
        except Exception as e:
            self.last_connect_error = str(e)
            print(f"{Colors.RED}Setup failed: {e}{Colors.RESET}")
            await self.mooshimeter.disconnect()
            return False
        
        # Wait after unlock
        await asyncio.sleep(0.5)
        
        return True
    
    async def configure_meter(self):
        """Configure meter for voltage and current readings."""
        if self.verbose_mode:
            print("Configuring meter...")
        
        # Setup callbacks for channel readings
        def ch1_callback(meter, value):
            self.last_sample_time = time.time()  # The meter is sending, even if we drop the value
            if not plausible(value):
                # An occasional junk value (e.g. -6e-33 in Current mode) just
                # keeps the last reading; a run of them means there's no reading
                self.ch1_rejected += 1
                if self.ch1_rejected >= REJECTS_BEFORE_BLANK:
                    self.ch1_value = None
                if self.verbose_mode:
                    print(f"\n[DEBUG] Ignoring implausible CH1 value: {value}")
                return
            self.ch1_rejected = 0
            if not self.accepting['ch1']:
                if self.verbose_mode:
                    print(f"\n[DEBUG] Ignoring stale CH1 value during reconfiguration: {value}")
                return
            # CH1:VALUE delivers all CH1 readings regardless of mapping mode
            if self.verbose_mode:
                print(f"\n[DEBUG] CH1:VALUE received: {value}")
            self.ch1_value = value
            self.sample_count += 1
            
            # Log data if logging is enabled and we have both values
            if self.logging_enabled and self.log_file and self.ch1_value is not None and self.ch2_value is not None:
                try:
                    import datetime
                    timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
                    self.log_sample_number += 1
                    # Get current rate and depth
                    rate_val, rate_str = self.rate_options[self.current_rate_idx]
                    depth_val, depth_str = self.depth_options[self.current_depth_idx]
                    self.log_file.write(f"{self.log_sample_number},{timestamp},{rate_str},{depth_str},"
                                        f"{self.ch1_label},{self.ch1_value},{self.ch1_unit},"
                                        f"{self.ch2_label},{self.ch2_value},{self.ch2_unit},"
                                        f"{self._reading_state('ch1')},{self._reading_state('ch2')},"
                                        f"{self._range_label('ch1')},{self._range_label('ch2')}\n")
                    self.log_file.flush()
                except Exception as e:
                    if self.verbose_mode:
                        print(f"\n[DEBUG] Logging error: {e}")
            
            # Check for continuity beep in diode mode; not while OVLD (e.g. a
            # negative external voltage, which is also below the threshold)
            if (self.ch1_modes[self.current_ch1_mode].get('beep') and value < self.beep_threshold
                    and not self._reading_state('ch1')):
                self.beep()
        
        def ch2_callback(meter, value):
            if not plausible(value):
                self.ch2_rejected += 1
                if self.ch2_rejected >= REJECTS_BEFORE_BLANK:
                    self.ch2_value = None
                if self.verbose_mode:
                    print(f"\n[DEBUG] Ignoring implausible CH2 value: {value}")
                return
            self.ch2_rejected = 0
            if not self.accepting['ch2']:
                if self.verbose_mode:
                    print(f"\n[DEBUG] Ignoring stale CH2 value during reconfiguration: {value}")
                return
            self.ch2_value = value
        
        meter = self.mooshimeter
        
        # Attach callbacks - attach BEFORE configuring channels
        meter.attach_callback('CH1:VALUE', ch1_callback)
        meter.attach_callback('CH2:VALUE', ch2_callback)
        # Range lists come from the meter's own config tree
        for mode in self.ch1_modes:
            if 'range' in mode:
                mode['ranges'] = self._tree_ranges(self._mode_node(mode), mode['unit'])
        self.ch2_ranges = self._tree_ranges('CH2:MAPPING:VOLTAGE', 'V')
        
        if self.verbose_mode:
            print("Callbacks attached")
        
        # CH2: Voltage
        await meter.send_command('CH2:MAPPING VOLTAGE')
        await meter.send_command(f'CH2:RANGE_I {self.current_voltage_range_idx}')
        await meter.send_command(f"CH2:ANALYSIS {self.ch2_mode['analysis']}")
        
        # Sample rate and depth: automatic for AC/DC, or whatever was
        # selected with R/D. Always sent: after a reconnect the meter's
        # settings are unknown
        await self._send_sampling(*self._target_sampling())
        
        # CH1: the selected mode (Current at startup, kept across reconnects)
        await self._apply_ch1_mode()

        await meter.send_command('SAMPLING:TRIGGER 2')  # 2 = continuous
        
        if self.verbose_mode:
            print("Configuration complete!")
            print("Waiting for samples... (if counter doesn't increment, callbacks aren't firing)")
        await asyncio.sleep(0.5)
    
    def _overloaded(self, channel: str, external_voltage: bool = True) -> bool:
        """Whether the channel's value is past its range: above the mode's
        over_factor x the limit, or outside the ADC's linear range
        (_linear_bounds). With external_voltage, also a resistance-like
        unsigned reading below -5 % of the limit: an external voltage drives
        the probes rather than a real reading."""
        value, mode, rng = getattr(self, f'{channel}_value'), self._mode(channel), self._range(channel)
        if value is None or rng is None:
            return False
        limit = rng[1]
        bounds = self._linear_bounds(mode, limit)
        return (abs(value) > mode.get('over_factor', OVER_RANGE_FACTOR) * limit
                or (bounds is not None and not bounds[0] < value < bounds[1])
                or (external_voltage and mode.get('unsigned', False) and value < NEGATIVE_OVERLOAD * limit))

    @classmethod
    def _linear_bounds(cls, mode, limit):
        """(low, high) readings within the ADC's linear range on this range,
        or None if the mode has no limits for it. In AC (RMS) a sine without
        DC offset is assumed: its peaks reach sqrt(2) x the reading."""
        limits = mode.get('linear_limits', {}).get(limit)
        if limits is None:
            return None
        neg, pos = limits
        if cls._is_ac(mode):
            peak = min(-neg, pos) / math.sqrt(2)
            return -peak, peak
        return neg, pos

    def _reading_state(self, channel: str) -> str:
        """'' for no value or a normal reading, 'OVLD' past the range, or
        '-OVLD' for a negative overload where the sign means something.
        Decides the display and the CSV flags."""
        if not self._overloaded(channel):
            return ''
        signed = not self._mode(channel).get('unsigned', False)
        return '-OVLD' if signed and getattr(self, f'{channel}_value') < 0 else 'OVLD'

    @staticmethod
    def _format_reading(value, limit, unit, color, state):
        """Fixed-width reading and its unit, e.g. ('    1.2642', 'MΩ').

        The value is scaled to the range's prefix so it always fits the
        column; '---' if there's no value; the state (see _reading_state)
        instead of the value when there is one.
        """
        prefix, factor = si_prefix(limit) if limit is not None else ('', 1.0)
        if value is None:
            return f"   {Colors.BOLD}---{Colors.RESET}    ", prefix + unit
        if state:
            return f"{Colors.BOLD}{Colors.RED}{state:^10s}{Colors.RESET}", prefix + unit
        return f"{Colors.BOLD}{color}{value / factor:>10.4f}{Colors.RESET}", prefix + unit
    
    def _overload_hint(self):
        """Status hint while a channel is overloaded and a higher range exists.
        (A resistance driven negative by an external voltage isn't helped by a
        higher range, so that case gives no hint.)"""
        for channel, key in (('ch1', 'S'), ('ch2', 'V')):
            if self._has_higher_range(channel) and self._overloaded(channel, external_voltage=False):
                return f"{channel.upper()} overload: press {key} for a higher range"
        return None
    
    def display_readings(self):
        """Display current readings in DMM-style with in-place updates."""
        if self.status_message and time.time() > self.status_expires:
            self.status_message = ""
            self.status_tag = None
        ch1_rng, ch2_rng = self._range('ch1'), self._range('ch2')
        ch1_str, ch1_unit = self._format_reading(
            self.ch1_value, ch1_rng[1] if ch1_rng else None, self.ch1_unit, Colors.CYAN,
            self._reading_state('ch1'))
        ch2_str, ch2_unit = self._format_reading(
            self.ch2_value, ch2_rng[1] if ch2_rng else None, self.ch2_unit, Colors.GREEN,
            self._reading_state('ch2'))
        
        # Without live RSSI reads (bleak only has them on macOS) the value is from the scan
        peripheral = self.mooshimeter.peripheral if self.mooshimeter else None
        rssi_note = "" if peripheral is None or peripheral.can_read_rssi else f" {Colors.DIM}(at connect){Colors.RESET}"
        
        # Rate and depth, marked while automatic
        rate = self.sample_rate + (' auto' if self.rate_auto else '')
        depth = self.sample_depth + (' auto' if self.depth_auto else '')

        # Range labels, e.g. " [10kΩ]"
        ch1_range_str = f" [{ch1_rng[0]}]" if ch1_rng else ""
        ch2_range_str = f" [{ch2_rng[0]}]" if ch2_rng else ""
        
        # Recording indicator with ANSI clear-to-end-of-line to ensure old text is erased
        if self.logging_enabled:
            recording_indicator = f"  {Colors.BOLD}{Colors.RED}● RECORDING{Colors.RESET}\033[K"
        else:
            recording_indicator = "\033[K"  # Clear to end of line (removes old RECORDING text)
        
        # Build complete display
        display = f"""
{'='*60}
{' '*15}{Colors.BOLD}Mooshimeter DMM - Live Readings{Colors.RESET}{recording_indicator}
{'='*60}

┌────────────────────────────────────────────────────────────┐
│  {Colors.DIM}CH1{Colors.RESET} {Colors.YELLOW}{self.ch1_label:10s}{Colors.RESET}:  {ch1_str} {Colors.YELLOW}{ch1_unit:4s}{Colors.RESET}{ch1_range_str:12s}              │
├────────────────────────────────────────────────────────────┤
│  {Colors.DIM}CH2{Colors.RESET} {Colors.YELLOW}{self.ch2_label:10s}{Colors.RESET}:  {ch2_str} {Colors.YELLOW}{ch2_unit:4s}{Colors.RESET}{ch2_range_str:12s}              │
└────────────────────────────────────────────────────────────┘
  RSSI: {Colors.CYAN}{self.rssi:4d} dBm{Colors.RESET}{rssi_note}  Samples: {Colors.MAGENTA}{self.sample_count:6d}{Colors.RESET}
  Rate: {rate:12s}  Depth: {depth:8s}

  {Colors.BOLD}Controls:{Colors.RESET} {Colors.GREEN}M/m{Colors.RESET}:CH1 Mode  {Colors.GREEN}S/s{Colors.RESET}:CH1 Range  {Colors.GREEN}V/v{Colors.RESET}:CH2 Range  {Colors.GREEN}1/2{Colors.RESET}:CH1/CH2 AC/DC
  {Colors.GREEN}R/r{Colors.RESET}:Rate  {Colors.GREEN}D/d{Colors.RESET}:Depth  {Colors.GREEN}L/l{Colors.RESET}:Log  {Colors.GREEN}Q{Colors.RESET}:Quit

  {self.status_message}
"""
        
        if self.verbose_mode:
            # Verbose mode appends each frame so debug output stays visible
            print("\n" + display, end="", flush=True)
        else:
            # Redraw from the top-left corner, clearing each line and everything
            # below, so stray output can never leave stale copies behind.
            # (Counting lines and moving up breaks as soon as anything else prints.)
            # Written to the terminal captured at startup: during a reconnect
            # attempt sys.stdout is redirected to hide the scan/connect output
            if not self.display_initialized:
                self.terminal.write("\033[2J")  # Clear screen once
            frame = "\n".join(line + "\033[K" for line in display.split("\n"))
            self.terminal.write("\033[H" + frame + "\033[J")
            self.terminal.flush()
        self.display_initialized = True
    
    async def run(self):
        """Main run loop."""
        try:
            # Track connection time
            import datetime
            connection_start = datetime.datetime.now()
            
            print("=" * 60)
            print("Mooshimeter Terminal Interface")
            print("=" * 60)
            
            # Scan and connect
            if not await self.scan_and_connect():
                return
            
            # Configure meter
            await self.configure_meter()
            
            # Set running flag
            self.running = True
            
            # Main display loop
            print("\nStarting measurements...\n")
            
            stall_warned = False
            self.last_sample_time = time.time()
            lost_at = None  # When the link went down, while reconnecting
            reconnect_attempts = 0
            # Periodic tasks are timed by the clock: a loop pass can take much
            # longer than 0.1 s (e.g. during a mode switch)
            last_rssi = last_debug = time.time()

            while self.running:
                try:
                    # Calculate uptime
                    uptime = (datetime.datetime.now() - connection_start).total_seconds()
                    
                    # Periodic heartbeat in verbose mode
                    if self.verbose_mode and time.time() - last_debug >= 10:
                        last_debug = time.time()
                        print(f"\n[DEBUG] Uptime: {uptime:.1f}s, Samples: {self.sample_count}")
                    
                    # Check if BLE is still connected; if not, keep trying to
                    # reconnect until it works or the user quits
                    if not self.mooshimeter.peripheral.connected:
                        if lost_at is None:
                            lost_at = time.time()
                            reconnect_attempts = 0
                            self.ch1_value = self.ch2_value = None
                            if self.verbose_mode:
                                print(f"\n[DEBUG] Connection lost after {uptime:.1f}s")
                        reconnect_attempts += 1
                        previous_error = self.last_connect_error if reconnect_attempts > 1 else ""
                        
                        def reconnect_status(attempt=reconnect_attempts, since=lost_at, why=previous_error):
                            status = f"Connection lost {time.time() - since:.0f}s ago, reconnecting (attempt {attempt})"
                            if why:
                                status += f"; last attempt: {why}"
                            return status + ". Press Q to quit."
                        if await self._reconnect(reconnect_status):
                            self.notify(f"Reconnected after {time.time() - lost_at:.0f}s", Colors.GREEN)
                            lost_at = None
                            self.last_sample_time = time.time()
                            connection_start = datetime.datetime.now()
                        continue
                    
                    
                    # Read RSSI from the connection every RSSI_INTERVAL seconds, in the
                    # background: on an idle link a read took about 750 ms, and
                    # it can take up to the 2 s timeout if the meter doesn't answer.
                    if time.time() - last_rssi >= RSSI_INTERVAL and (self.rssi_task is None or self.rssi_task.done()):
                        last_rssi = time.time()
                        self.rssi_task = asyncio.create_task(self._refresh_rssi())
                    
                    # Check if connection is still alive (samples incrementing)
                    silent_for = time.time() - self.last_sample_time
                    if silent_for > 5.0:
                        # Don't overwrite another message (e.g. an error) while it's shown
                        if self.status_tag == 'stall' or not self.status_message:
                            self.notify(f"Warning: no new samples for {silent_for:.0f} seconds",
                                        echo=not stall_warned, tag='stall')
                        stall_warned = True
                    elif stall_warned:
                        self.clear_status('stall')  # Samples resumed
                        stall_warned = False
                    
                    # Point to a higher range while a manual range is overloaded
                    hint = self._overload_hint()
                    if hint and (self.status_tag == 'overload' or not self.status_message):
                        self.notify(hint, echo=False, tag='overload')
                    elif not hint:
                        self.clear_status('overload')
                    
                    # Retry a failed automatic rate/depth change
                    await self._resync_sampling(time.time())

                    # Update display
                    self.display_readings()
                    
                    # Process keyboard input
                    await self.process_keyboard_input()
                    await asyncio.sleep(0.1)
                except Exception as e:
                    self.notify(f"Error in main loop: {e}", Colors.RED)
                    if self.verbose_mode:
                        import traceback
                        traceback.print_exc()
                    await asyncio.sleep(1.0)  # Wait a bit before retrying
        
        except KeyboardInterrupt:
            print("\n\nShutting down...")
            self.running = False
        
        except Exception as e:
            print(f"\nError: {e}")
            import traceback
            traceback.print_exc()
        
        finally:
            # Restore terminal settings
            self._restore_keyboard()
            
            # Cleanup
            if self.rssi_task is not None:
                self.rssi_task.cancel()
            if self.mooshimeter:
                await self.mooshimeter.disconnect()
            print("Disconnected. Goodbye!")


def enable_windows_escape_codes():
    """Let the classic Windows console (cmd.exe, PowerShell's window, the exe
    started by double-click) interpret the escape codes the live display
    uses; Windows Terminal already does. Elsewhere this does nothing."""
    if os.name != 'nt':
        return
    import ctypes
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
    mode = ctypes.c_uint32()
    if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        kernel32.SetConsoleMode(handle, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING


async def main():
    """Main entry point."""
    enable_windows_escape_codes()
    # Parse command line arguments
    parser = argparse.ArgumentParser(description='Mooshimeter Terminal Interface')
    parser.add_argument('--verbose', '-v', action='store_true', 
                        help='Enable verbose debug output')
    args = parser.parse_args()
    
    terminal = MooshimeterTerminal(verbose=args.verbose)
    await terminal.run()


if __name__ == "__main__":
    # Run the async main function
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nExiting...")
        sys.exit(0)
