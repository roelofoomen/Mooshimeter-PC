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
import sys
import time
import platform
import argparse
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

from src.ble_adapter import BLEAdapter, BLEPeripheral
from src.mooshimeter import Mooshimeter, MooshimeterUUIDs
from src.uuid_utils import UUID


class MooshimeterTerminal:
    """Terminal interface for Mooshimeter DMM."""
    
    def __init__(self, verbose=False):
        """Initialize terminal interface."""
        self.mooshimeter: Optional[Mooshimeter] = None
        self.running = False
        self.display_initialized = False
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
        
        # Measurement modes for CH1
        self.ch1_modes = [
            {'name': 'Current', 'unit': 'A', 'mapping': 0, 'range': 0},  # Current 10A
            {'name': 'Resistance', 'unit': 'Ω', 'mapping': 2, 'range': 1},  # Shared, 10kΩ range (CH1:RANGE_I 1)
            {'name': 'Diode', 'unit': 'V', 'mapping': 2},  # Shared, diode
        ]
        self.current_ch1_mode = 0
        
        # Voltage range tracking for CH2
        self.current_voltage_range_idx = 1  # Start with 60V
        
        # Measurement values
        self.ch1_value = None
        self.ch1_label = "CH1"
        self.ch1_unit = ""
        self.ch1_range = ""
        
        self.ch2_value = None
        self.ch2_label = "CH2"
        self.ch2_unit = ""
        self.ch2_range = ""
        
        self.sample_rate = "Unknown"
        self.sample_depth = "Unknown"
        self.rssi = -100  # Signal strength
        
        # Data logging
        self.logging_enabled = False
        self.log_file = None
        self.log_filename = None
        self.log_sample_number = 0  # Counter for logged samples
        
        # Continuity beep state
        self.last_beep_time = 0
        self.beep_threshold = 0.5  # Voltage threshold for continuity beep in diode mode
    
    def _setup_keyboard(self):
        """Setup non-blocking keyboard input based on platform."""
        self.keyboard_method = None
        
        try:
            # Try Unix/Linux first (termios)
            import select
            import tty
            import termios
            self.keyboard_method = 'termios'
            self.old_terminal_settings = termios.tcgetattr(sys.stdin)
            tty.setcbreak(sys.stdin.fileno())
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
                import select
                if select.select([sys.stdin], [], [], 0)[0]:
                    return sys.stdin.read(1)
            elif self.keyboard_method == 'msvcrt':
                # Windows (cmd.exe/PowerShell)
                import msvcrt
                if msvcrt.kbhit():
                    return msvcrt.getch().decode('utf-8', errors='ignore')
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
    

    
    async def process_keyboard_input(self):
        """Process keyboard commands."""
        key = self.check_keyboard()
        if key:
            
            if key == 'R':
                # Cycle sample rate UP
                self.current_rate_idx = (self.current_rate_idx + 1) % len(self.rate_options)
                rate_val, rate_str = self.rate_options[self.current_rate_idx]
                await self.mooshimeter.send_command(f'SAMPLING:RATE {rate_val}')
                self.sample_rate = f"{rate_str} Hz"
            
            elif key == 'r':
                # Cycle sample rate DOWN
                self.current_rate_idx = (self.current_rate_idx - 1) % len(self.rate_options)
                rate_val, rate_str = self.rate_options[self.current_rate_idx]
                await self.mooshimeter.send_command(f'SAMPLING:RATE {rate_val}')
                self.sample_rate = f"{rate_str} Hz"
            
            elif key == 'D':
                # Cycle sample depth UP
                self.current_depth_idx = (self.current_depth_idx + 1) % len(self.depth_options)
                depth_val, depth_str = self.depth_options[self.current_depth_idx]
                await self.mooshimeter.send_command(f'SAMPLING:DEPTH {depth_val}')
                self.sample_depth = depth_str
            
            elif key == 'd':
                # Cycle sample depth DOWN
                self.current_depth_idx = (self.current_depth_idx - 1) % len(self.depth_options)
                depth_val, depth_str = self.depth_options[self.current_depth_idx]
                await self.mooshimeter.send_command(f'SAMPLING:DEPTH {depth_val}')
                self.sample_depth = depth_str
            
            elif key == 'M':
                # Cycle CH1 mode UP
                self.current_ch1_mode = (self.current_ch1_mode + 1) % len(self.ch1_modes)
                mode = self.ch1_modes[self.current_ch1_mode]
                
                # Stop sampling to reconfigure
                await self.mooshimeter.send_command('SAMPLING:TRIGGER 0')
                await asyncio.sleep(0.1)
                
                # Configure the mode
                await self.mooshimeter.send_command(f'CH1:MAPPING {mode["mapping"]}')
                
                if mode['name'] == 'Diode':
                    await self.mooshimeter.send_command('SHARED 2')  # 2 = DIODE
                    await self.mooshimeter.send_command('CH1:ANALYSIS 0')  # 0 = MEAN
                elif mode['name'] == 'Resistance':
                    # Configure resistance mode with proper range
                    await self.mooshimeter.send_command('SHARED 1')  # 1 = RESISTANCE
                    await asyncio.sleep(0.05)
                    res_range = mode.get('res_range_idx', 1)
                    await self.mooshimeter.send_command(f'SHARED:RESISTANCE {res_range}')
                    await asyncio.sleep(0.05)
                    await self.mooshimeter.send_command('CH1:ANALYSIS 0')  # 0 = MEAN
                else:
                    # Current mode - use CH1:RANGE_I
                    if mode['range'] is not None:
                        await self.mooshimeter.send_command(f'CH1:RANGE_I {mode["range"]}')
                    await self.mooshimeter.send_command('CH1:ANALYSIS 0')  # 0 = MEAN
                
                # Restart sampling
                await asyncio.sleep(0.1)
                await self.mooshimeter.send_command('SAMPLING:TRIGGER 2')
                
                self.ch1_label = mode['name']
                self.ch1_unit = mode['unit']
                # Set initial range display
                if mode['name'] == 'Current':
                    self.ch1_range = '10A'
                elif mode['name'] == 'Resistance':
                    self.ch1_range = '10kΩ'
                elif mode['name'] == 'Diode':
                    self.ch1_range = ''
            
            elif key == 'm':
                # Cycle CH1 mode DOWN
                self.current_ch1_mode = (self.current_ch1_mode - 1) % len(self.ch1_modes)
                mode = self.ch1_modes[self.current_ch1_mode]
                
                # Stop sampling to reconfigure
                await self.mooshimeter.send_command('SAMPLING:TRIGGER 0')
                await asyncio.sleep(0.1)
                
                # Configure the mode
                await self.mooshimeter.send_command(f'CH1:MAPPING {mode["mapping"]}')
                
                if mode['name'] == 'Diode':
                    await self.mooshimeter.send_command('SHARED 2')  # DIODE
                    await self.mooshimeter.send_command('CH1:ANALYSIS 0')  # 0 = MEAN
                elif mode['name'] == 'Resistance':
                    # Configure resistance mode
                    await self.mooshimeter.send_command('SHARED 1')  # 1 = RESISTANCE
                    await asyncio.sleep(0.05)
                    # Set default resistance range using CH1:RANGE_I
                    if mode['range'] is not None:
                        await self.mooshimeter.send_command(f'CH1:RANGE_I {mode["range"]}')
                    await self.mooshimeter.send_command('CH1:ANALYSIS 0')  # 0 = MEAN
                else:
                    # Current mode - use CH1:RANGE_I
                    if mode['range'] is not None:
                        await self.mooshimeter.send_command(f'CH1:RANGE_I {mode["range"]}')
                    await self.mooshimeter.send_command('CH1:ANALYSIS 0')  # 0 = MEAN
                
                # Restart sampling
                await asyncio.sleep(0.1)
                await self.mooshimeter.send_command('SAMPLING:TRIGGER 2')
                
                self.ch1_label = mode['name']
                self.ch1_unit = mode['unit']
                # Set initial range display
                if mode['name'] == 'Current':
                    self.ch1_range = '10A'
                elif mode['name'] == 'Resistance':
                    self.ch1_range = '10kΩ'
                elif mode['name'] == 'Diode':
                    self.ch1_range = ''
            
            elif key == 'S':
                # Scale UP (increase range)
                mode_name = self.ch1_modes[self.current_ch1_mode]['name']
                if mode_name == 'Resistance':
                    # Resistance uses CH1:RANGE_I - 0=1kΩ, 1=10kΩ, 2=100kΩ, 3=1MΩ, 4=10MΩ
                    ranges = [(0, '1kΩ'), (1, '10kΩ'), (2, '100kΩ'), (3, '1MΩ'), (4, '10MΩ')]
                    current = self.ch1_modes[self.current_ch1_mode].get('range', 1)
                    current = (current + 1) % len(ranges)
                    self.ch1_modes[self.current_ch1_mode]['range'] = current
                    if self.verbose_mode:
                        print(f"\n[DEBUG] Changing resistance range to {ranges[current][1]} (CH1:RANGE_I {current})")
                    await self.mooshimeter.send_command(f'CH1:RANGE_I {current}')
                    self.ch1_range = ranges[current][1]
                elif mode_name == 'Current':
                    # Current only has 10A range (fixed)
                    if self.verbose_mode:
                        print("\n[DEBUG] Current has only one range (10A)")
                    pass
            
            elif key == 's':
                # Scale DOWN (decrease range)
                mode_name = self.ch1_modes[self.current_ch1_mode]['name']
                if mode_name == 'Resistance':
                    # Resistance uses CH1:RANGE_I - 0=1kΩ, 1=10kΩ, 2=100kΩ, 3=1MΩ, 4=10MΩ
                    ranges = [(0, '1kΩ'), (1, '10kΩ'), (2, '100kΩ'), (3, '1MΩ'), (4, '10MΩ')]
                    current = self.ch1_modes[self.current_ch1_mode].get('range', 1)
                    current = (current - 1) % len(ranges)
                    self.ch1_modes[self.current_ch1_mode]['range'] = current
                    if self.verbose_mode:
                        print(f"\n[DEBUG] Changing resistance range to {ranges[current][1]} (CH1:RANGE_I {current})")
                    await self.mooshimeter.send_command(f'CH1:RANGE_I {current}')
                    self.ch1_range = ranges[current][1]
                    await self.mooshimeter.send_command('SAMPLING:TRIGGER 2')  # Restart continuous
                    self.ch1_range = ranges[current][1]
                elif mode_name == 'Current':
                    # Current only has 10A range (fixed)
                    if self.verbose_mode:
                        print("\n[DEBUG] Current has only one range (10A)")
                    pass
            
            elif key == 'V':
                # Scale UP CH2 (Voltage range)
                ranges = [(0, '1.2V'), (1, '60V'), (2, '600V')]
                self.current_voltage_range_idx = (self.current_voltage_range_idx + 1) % len(ranges)
                await self.mooshimeter.send_command(f'CH2:RANGE_I {ranges[self.current_voltage_range_idx][0]}')
                self.ch2_range = ranges[self.current_voltage_range_idx][1]
            
            elif key == 'v':
                # Scale DOWN CH2 (Voltage range)
                ranges = [(0, '1.2V'), (1, '60V'), (2, '600V')]
                self.current_voltage_range_idx = (self.current_voltage_range_idx - 1) % len(ranges)
                await self.mooshimeter.send_command(f'CH2:RANGE_I {ranges[self.current_voltage_range_idx][0]}')
                self.ch2_range = ranges[self.current_voltage_range_idx][1]
            
            elif key == 'L':
                # Start logging
                if not self.logging_enabled:
                    import datetime
                    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                    self.log_filename = f"mooshimeter_log_{timestamp}.csv"
                    try:
                        self.log_file = open(self.log_filename, 'w')
                        # Write CSV column headers with rate/depth as columns
                        self.log_file.write(f"Sample,Timestamp,Rate_Hz,Depth_samples,{self.ch1_label} ({self.ch1_unit}),{self.ch2_label} ({self.ch2_unit})\n")
                        self.log_file.flush()
                        self.log_sample_number = 0
                        self.logging_enabled = True
                    except Exception as e:
                        pass  # Silently handle errors
                        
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
    
    async def scan_and_connect(self, timeout: float = 5.0) -> bool:
        """
        Scan for Mooshimeter and connect to strongest signal.
        
        Args:
            timeout: Scan timeout in seconds
            
        Returns:
            True if connected successfully
        """
        print("=" * 60)
        print("Mooshimeter Terminal Interface")
        print("=" * 60)
        print(f"Scanning for BLE devices for {timeout} seconds...")
        sys.stdout.flush()
        
        # Scan for devices with Mooshimeter service
        peripherals = await BLEAdapter.scan(
            duration=timeout,
            service_uuids=[MooshimeterUUIDs.METER_SERVICE]
        )
        
        print(f"Found {len(peripherals)} device(s)")
        sys.stdout.flush()
        
        if not peripherals:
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
        
        self.mooshimeter = Mooshimeter(peripheral)
        self.mooshimeter.verbose = self.verbose_mode  # Enable verbose mode in mooshimeter
        await self.mooshimeter.connect()
        
        # Load configuration tree
        await self.mooshimeter.load_tree()
        
        # Wait for tree to fully load
        await asyncio.sleep(1.5)
        
        # Unlock the meter
        await self.mooshimeter.unlock()
        
        # Wait after unlock
        await asyncio.sleep(0.5)
        
        return True
    
    async def configure_meter(self):
        """Configure meter for voltage and current readings."""
        if self.verbose_mode:
            print("Configuring meter...")
        
        # Setup callbacks for channel readings
        def ch1_callback(meter, value):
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
                    self.log_file.write(f"{self.log_sample_number},{timestamp},{rate_str},{depth_str},{self.ch1_value},{self.ch2_value}\n")
                    self.log_file.flush()
                except Exception as e:
                    if self.verbose_mode:
                        print(f"\n[DEBUG] Logging error: {e}")
            
            # Check for continuity beep in diode mode
            if self.ch1_modes[self.current_ch1_mode]['name'] == 'Diode':
                if value is not None and value < self.beep_threshold:
                    self.beep()
        
        def ch2_callback(meter, value):
            self.ch2_value = value
        
        meter = self.mooshimeter
        
        # Attach callbacks - attach BEFORE configuring channels
        meter.attach_callback('CH1:VALUE', ch1_callback)
        meter.attach_callback('CH2:VALUE', ch2_callback)
        
        if self.verbose_mode:
            print("Callbacks attached")
        
        # Configure channels based on settings
        # CH1: Current (10A range)
        await meter.send_command('CH1:MAPPING 0')  # 0=current
        await meter.send_command('CH1:RANGE_I 0')  # 0=10A range
        await meter.send_command('CH1:ANALYSIS 0')  # 0=MEAN (continuous)
        self.ch1_label = "Current"
        self.ch1_unit = "A"
        self.ch1_range = "10A"
        
        # CH2: Voltage (60V range - middle range)
        await meter.send_command('CH2:MAPPING 0')  # 0=voltage
        await meter.send_command('CH2:RANGE_I 1')  # 1=60V range
        await meter.send_command('CH2:ANALYSIS 0')  # 0=MEAN (continuous)
        self.ch2_label = "Voltage"
        self.ch2_unit = "V"
        self.ch2_range = "60V"
        
        # Set sample rate (0 = 125 Hz)
        await meter.send_command('SAMPLING:RATE 0')
        self.sample_rate = "125 Hz"
        
        # Set sample depth (0 = 32 for faster updates)
        await meter.send_command('SAMPLING:DEPTH 0')
        self.sample_depth = "32"
        
        # Start continuous sampling - use value 2 for continuous!
        await meter.send_command('SAMPLING:TRIGGER 2')  # 2 = continuous
        
        if self.verbose_mode:
            print("Configuration complete!")
            print("Waiting for samples... (if counter doesn't increment, callbacks aren't firing)")
        await asyncio.sleep(0.5)
    
    def display_readings(self):
        """Display current readings in DMM-style with in-place updates."""
        # Format values with colors - filter garbage values
        if self.ch1_value is not None and abs(self.ch1_value) < 1e15:  # Filter unreasonable values
            # Check if value is out of range
            if self.ch1_label == 'Resistance' and hasattr(self, 'ch1_modes'):
                mode = self.ch1_modes[self.current_ch1_mode]
                range_idx = mode.get('range', 1)
                # Range limits: 0=1kΩ, 1=10kΩ, 2=100kΩ, 3=1MΩ, 4=10MΩ
                range_limits = [1000.0, 10000.0, 100000.0, 1000000.0, 10000000.0]
                if range_idx < len(range_limits) and self.ch1_value > range_limits[range_idx]:
                    ch1_str = f"{Colors.BOLD}{Colors.RED}   OPEN   {Colors.RESET}"
                else:
                    ch1_str = f"{Colors.BOLD}{Colors.CYAN}{self.ch1_value:>10.4f}{Colors.RESET}"
            elif self.ch1_label == 'Current':
                # Current only has 10A range (fixed), show OVER if > 10A
                if abs(self.ch1_value) > 10.0:
                    ch1_str = f"{Colors.BOLD}{Colors.RED}   OVER   {Colors.RESET}"
                else:
                    ch1_str = f"{Colors.BOLD}{Colors.CYAN}{self.ch1_value:>10.4f}{Colors.RESET}"
            else:
                ch1_str = f"{Colors.BOLD}{Colors.CYAN}{self.ch1_value:>10.4f}{Colors.RESET}"
        else:
            ch1_str = f"   {Colors.BOLD}---{Colors.RESET}    "
        
        if self.ch2_value is not None and abs(self.ch2_value) < 1e15:  # Filter unreasonable values
            # Check if voltage is out of range
            if self.ch2_label == 'Voltage':
                # Voltage range limits: 0=60V, 1=600V
                range_limits = [60.0, 600.0]
                range_idx = 0 if self.ch2_range == '60V' else 1
                if range_idx < len(range_limits) and abs(self.ch2_value) > range_limits[range_idx]:
                    ch2_str = f"{Colors.BOLD}{Colors.RED}   OVER   {Colors.RESET}"
                else:
                    ch2_str = f"{Colors.BOLD}{Colors.GREEN}{self.ch2_value:>10.4f}{Colors.RESET}"
            else:
                ch2_str = f"{Colors.BOLD}{Colors.GREEN}{self.ch2_value:>10.4f}{Colors.RESET}"
        else:
            ch2_str = f"   {Colors.BOLD}---{Colors.RESET}    "
        
        # Add range info if available
        ch1_range_str = f" [{self.ch1_range}]" if self.ch1_range else ""
        ch2_range_str = f" [{self.ch2_range}]" if self.ch2_range else ""
        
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
│  {Colors.DIM}CH1{Colors.RESET} {Colors.YELLOW}{self.ch1_label:10s}{Colors.RESET}:  {ch1_str} {Colors.YELLOW}{self.ch1_unit:4s}{Colors.RESET}{ch1_range_str:12s}              │
├────────────────────────────────────────────────────────────┤
│  {Colors.DIM}CH2{Colors.RESET} {Colors.YELLOW}{self.ch2_label:10s}{Colors.RESET}:  {ch2_str} {Colors.YELLOW}{self.ch2_unit:4s}{Colors.RESET}{ch2_range_str:12s}              │
└────────────────────────────────────────────────────────────┘
  RSSI: {Colors.CYAN}{self.rssi:4d} dBm{Colors.RESET}  Samples: {Colors.MAGENTA}{self.sample_count:6d}{Colors.RESET}
  Rate: {self.sample_rate:8s}  Depth: {self.sample_depth:4s}

  {Colors.BOLD}Controls:{Colors.RESET} {Colors.GREEN}M/m{Colors.RESET}:CH1 Mode  {Colors.GREEN}S/s{Colors.RESET}:CH1 Range  {Colors.GREEN}V/v{Colors.RESET}:CH2 Range
  {Colors.GREEN}R/r{Colors.RESET}:Rate  {Colors.GREEN}D/d{Colors.RESET}:Depth  {Colors.GREEN}L/l{Colors.RESET}:Log  {Colors.GREEN}Q{Colors.RESET}:Quit
"""
        
        if not self.display_initialized:
            # First time - just print it
            print(display, end="", flush=True)
            self.display_initialized = True
        else:
            # Subsequent times - move cursor to home position and reprint
            # BUT in verbose mode, just print newlines instead to preserve debug output
            if self.verbose_mode:
                print("\n" + display, end="", flush=True)
            else:
                # Display has 15 lines total (blank, =, title, =, blank, 5 box lines, RSSI, Rate, blank, 2 control lines)
                num_lines = 15
                # Move cursor up to start of display and rewrite
                sys.stdout.write(f"\033[{num_lines}A")
                sys.stdout.write(display)
                sys.stdout.flush()
    
    async def run(self):
        """Main run loop."""
        try:
            # Track connection time
            import datetime
            connection_start = datetime.datetime.now()
            
            # Scan and connect
            if not await self.scan_and_connect():
                return
            
            # Configure meter
            await self.configure_meter()
            
            # Set running flag
            self.running = True
            
            # Main display loop
            print("\nStarting measurements...\n")
            
            last_sample_count = 0
            stall_counter = 0
            loop_counter = 0
            reconnect_attempts = 0
            max_reconnect_attempts = 3
            rssi_check_counter = 0
            
            while self.running:
                try:
                    loop_counter += 1
                    
                    # Calculate uptime
                    uptime = (datetime.datetime.now() - connection_start).total_seconds()
                    
                    # Periodic heartbeat in verbose mode
                    if self.verbose_mode and loop_counter % 20 == 0:  # Every 10 seconds
                        print(f"\n[DEBUG] Loop #{loop_counter}, Uptime: {uptime:.1f}s, Samples: {self.sample_count}")
                    
                    # Check if BLE is still connected
                    if self.mooshimeter.peripheral.client and not self.mooshimeter.peripheral.client.is_connected:
                        elapsed = uptime
                        print(f"\n{Colors.YELLOW}BLE connection lost after {elapsed:.1f} seconds! Attempting to reconnect...{Colors.RESET}")
                        
                        # Try to reconnect
                        reconnect_attempts += 1
                        if reconnect_attempts > max_reconnect_attempts:
                            print(f"\n{Colors.RED}Failed to reconnect after {max_reconnect_attempts} attempts.{Colors.RESET}")
                            self.running = False
                            break
                        
                        try:
                            # Disconnect cleanly
                            await self.mooshimeter.disconnect()
                            await asyncio.sleep(2)  # Wait before reconnecting
                            
                            # Reconnect
                            print(f"{Colors.CYAN}Reconnecting (attempt {reconnect_attempts}/{max_reconnect_attempts})...{Colors.RESET}")
                            if not await self.scan_and_connect():
                                print(f"{Colors.RED}Reconnection failed{Colors.RESET}")
                                continue
                            
                            # Reconfigure
                            await self.configure_meter()
                            print(f"{Colors.GREEN}Reconnected successfully!{Colors.RESET}")
                            reconnect_attempts = 0  # Reset counter on success
                            last_sample_count = 0
                            stall_counter = 0
                            connection_start = datetime.datetime.now()  # Reset connection timer
                            continue
                            
                        except Exception as e:
                            print(f"\n{Colors.RED}Reconnection error: {e}{Colors.RESET}")
                            await asyncio.sleep(2)
                            continue
                    
                    # Reset reconnect counter if connected
                    if reconnect_attempts > 0:
                        reconnect_attempts = 0
                    
                    # Update RSSI periodically (every 10 seconds, less frequent to avoid interference)
                    rssi_check_counter += 1
                    if rssi_check_counter >= 100:  # Every 10 seconds (0.1s * 100)
                        try:
                            # Update RSSI by scanning (less frequently to avoid BLE conflicts)
                            self.rssi = await self.mooshimeter.peripheral.update_rssi()
                            if self.verbose_mode:
                                print(f"\n[DEBUG] RSSI updated: {self.rssi} dBm")
                        except Exception as e:
                            if self.verbose_mode:
                                print(f"\n[DEBUG] RSSI update error: {e}")
                        rssi_check_counter = 0
                    
                    # Keep-alive: Send command every 5 seconds to prevent timeout
                    # More aggressive than original to prevent BLE disconnect
                    if loop_counter % 50 == 0 and loop_counter > 0:  # Every 5 seconds (0.1s * 50)
                        try:
                            # Send pcb_version command as keep-alive (same as original code)
                            # Note: command must be lowercase to match tree
                            await self.mooshimeter.send_command('pcb_version')
                            if self.verbose_mode:
                                print(f"\n[DEBUG] Keep-alive sent at {uptime:.1f}s")
                        except Exception as e:
                            print(f"\n{Colors.RED}[ERROR] Keep-alive failed after {uptime:.1f}s: {e}{Colors.RESET}")
                            import traceback
                            traceback.print_exc()
                    
                    # Check if connection is still alive (samples incrementing)
                    if self.sample_count == last_sample_count:
                        stall_counter += 1
                        if stall_counter > 50:  # 5 seconds with no new samples (0.1s * 50)
                            print(f"\n{Colors.YELLOW}Warning: No new samples for 5 seconds (loop #{loop_counter}){Colors.RESET}")
                            stall_counter = 0
                    else:
                        stall_counter = 0
                    last_sample_count = self.sample_count
                    
                    # Update display
                    self.display_readings()
                    
                    # Debug: Show that main loop is running
                    if self.verbose_mode and loop_counter % 10 == 0:
                        print(f"\n[DEBUG] Main loop iteration {loop_counter}, queue size: {self.key_queue.qsize()}")
                    
                    # Process keyboard input
                    await self.process_keyboard_input()
                    await asyncio.sleep(0.1)
                except Exception as e:
                    print(f"\n{Colors.RED}Error in main loop: {e}{Colors.RESET}")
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
            if self.mooshimeter:
                await self.mooshimeter.disconnect()
            print("Disconnected. Goodbye!")


async def main():
    """Main entry point."""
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
