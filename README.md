# Mooshimeter Terminal Interface

A modern, cross-platform Python terminal interface for the Mooshimeter Bluetooth Low Energy (BLE) DMM with real-time measurements, interactive controls, and data logging.

## Features

- ✅ **Cross-platform**: Works on Windows 10/11, Linux, and macOS
- ✅ **Native BLE**: Uses built-in Bluetooth (no BLED112 dongle required)
- ✅ **Python 3**: Modern Python 3.7+ compatible
- ✅ **Real-time Display**: Live DMM-style terminal interface with 10Hz refresh rate
- ✅ **Interactive Controls**: Keyboard shortcuts for all settings
- ✅ **Multiple Modes**: Current, Voltage, Resistance, Diode measurements
- ✅ **Auto-ranging**: Automatic and manual range selection
- ✅ **Overload Detection**: OVLD indicator, with a hint to select a higher range
- ✅ **Data Logging**: CSV export with timestamps
- ✅ **Standalone Executable**: Build Windows executable with PyInstaller

## Requirements

- Python 3.7 or higher
- Bluetooth Low Energy (BLE) capable hardware
- Windows 10/11 (with Windows Runtime), Linux with BlueZ, or macOS 10.12+

## Installation

1. Clone or download this repository

2. Install dependencies:
```bash
pip install -r requirements.txt
```

## Usage

### Running from Python

```bash
python main.py              # Normal mode
python main.py -v           # Verbose mode (debug output)
```

### Building Standalone Executable

**Windows:**
```bash
make build                  # Builds mooshimeter.exe in dist/
make clean                  # Clean build artifacts
```

The executable will be created at `dist/mooshimeter.exe` and can run on any Windows machine without Python installed.

**Note:** Keyboard input works on **Git Bash**, **Command Prompt (cmd.exe)**, and **PowerShell**.

### Interactive Controls

Once connected, use these keyboard shortcuts:

| Key | Action |
|-----|--------|
| **M** / **m** | Change CH1 mode (Current/Resistance/Diode) |
| **S** / **s** | Increase/Decrease resistance range (1kΩ - 10MΩ) |
| **V** / **v** | Switch voltage range (60V ⇄ 600V) |
| **1** | CH1 AC ⇄ DC (Current mode only; AC shows as "Current AC") |
| **2** | CH2 AC ⇄ DC (AC shows as "Voltage AC") |
| **R** / **r** | Increase/Decrease sample rate (makes the rate manual until restart) |
| **D** / **d** | Increase/Decrease sample depth (makes the depth manual until restart) |
| **L** | Start data logging to CSV |
| **l** | Stop data logging |
| **Q** / **q** | Quit application |

### Measurement Modes

**CH1 (Upper):**
- **Current**: 10A fixed range
- **Resistance**: 1kΩ, 10kΩ, 100kΩ, 1MΩ, 10MΩ ranges
- **Diode**: Diode test mode

**CH2 (Lower):**
- **Voltage**: 60V or 600V ranges

### Range Indicators

The display shows current ranges in brackets:
```
│  CH1 Resistance:   1000.64 Ω   [1kΩ]     │
│  CH2 Voltage   :      3.30 V   [60V]     │
```

**Overload Indicators:**
- **OVLD**: The reading is outside the selected range, in any mode. A meter can't tell an open circuit from a value
  above the range, so open probes show **OVLD** too. When a higher range exists, the status line says which key selects
  it (**S** for CH1, **V** for CH2). A negative voltage or current past the range shows **-OVLD**. A resistance well
  below zero (under −5 % of the range) also shows **OVLD**: an external voltage is driving the probes
- **Voltage limits from the ADC:** on the 60V range, readings are only guaranteed down to −64.1 V (the ADC's linear
  input range), so **-OVLD** shows from there. In AC, **OVLD** shows from 45.3 V RMS on 60V (the manual's 45 V AC
  range) and from 650 V RMS on 600V. That assumes a sine (peaks at √2 × the RMS value) without a DC offset: peakier
  waveforms clip earlier, and with an offset the meter's AC reading includes the DC part and the peaks shift

Values are shown in the range's unit, e.g. `4.7002 kΩ` on the 10kΩ range.

### Data Logging

Press **L** to start logging measurements to a CSV file. The file is automatically named with a timestamp:
```
mooshimeter_log_20260202_143022.csv
```

CSV format:
```csv
Sample,Timestamp,Rate_Hz,Depth_samples,CH1_Mode,CH1_Value,CH1_Unit,CH2_Mode,CH2_Value,CH2_Unit,CH1_Flag,CH2_Flag,CH1_Range,CH2_Range
1,2026-02-02 14:30:22.123,125,32,Current,0.0024,A,Voltage,3.3012,V,,,10A,60V
2,2026-02-02 14:30:22.483,125,32,Current,0.0025,A,Voltage,3.2998,V,,,10A,60V
3,2026-02-02 14:30:22.843,125,32,Current,0.0026,A,Voltage,-66.2041,V,,-OVLD,10A,60V
4,2026-02-02 14:30:23.203,125,32,Resistance,1012.5,Ω,Voltage,3.3001,V,,,10kΩ,60V
...
```

**CSV Columns:**
- **Sample**: Sequential counter for each logged measurement
- **Timestamp**: Absolute time when measurement was received
- **Rate_Hz**: Sample rate at the time of this measurement
- **Depth_samples**: Sample depth at the time of this measurement
- **CH1_Mode/CH2_Mode**: Measurement mode of each channel for this row (CH1 can change with **M** while logging)
- **CH1_Value/CH2_Value**: Measurement values
- **CH1_Unit/CH2_Unit**: Unit of each value
- **CH1_Flag/CH2_Flag**: Empty for a normal reading, `OVLD` or `-OVLD` where the display shows them. The value column
  keeps the meter's raw value either way
- **CH1_Range/CH2_Range**: Selected range of each channel for this row, e.g. `600V` or `10kΩ`; empty for a
  mode without ranges

**Important Notes:**
- Rate and depth are logged **per sample** so changes during logging are captured accurately
- Each logged value is the **average** (DC) or **RMS** (AC) of one buffer of `Depth_samples` raw samples
- One buffer covers `Depth_samples / Rate_Hz` seconds: at Rate_Hz=1000 and Depth_samples=32, 32 ms
- Values arrive less often than that: after each buffer the meter spends time processing it before it samples the next. Measured 0.36 s apart at 125 Hz / 32
- In AC the log gets about as many rows per second as in DC: at 4000 Hz / 256 the meter spends most of each interval processing the buffer, not filling it

Press **l** (lowercase) to stop logging. A red **● RECORDING** indicator appears in the title bar while logging is active.

### Display Interface

```
============================================================
               Mooshimeter DMM - Live Readings  ● RECORDING
============================================================

┌────────────────────────────────────────────────────────────┐
│  CH1 Resistance:   1000.64 Ω   [1kΩ]                       │
├────────────────────────────────────────────────────────────┤
│  CH2 Voltage   :      3.30 V   [60V]                       │
└────────────────────────────────────────────────────────────┘
  RSSI: -65 dBm  Samples:    142
  Rate: 125 Hz auto   Depth: 32 auto

  Controls: M/m:CH1 Mode  S/s:CH1 Range  V/v:CH2 Range  1/2:CH1/CH2 AC/DC
  R/r:Rate  D/d:Depth  L/l:Log  Q:Quit
```

- **RSSI**: Bluetooth signal strength
- **Samples**: Total samples received since connection
- **Rate**: Current sample rate (Hz)
- **Depth**: Sample buffer depth
- **auto**: rate and depth follow AC/DC: 125 Hz / 32 in DC, 4000 Hz / 256 while a channel is AC (at 125 Hz the meter's filter leaves less than half of a 50 Hz signal). **R** or **D** makes the pressed one manual until restart
- After a rate or depth change both channels show `---` until the meter acknowledges it; readings resume with the next buffer

## Project Structure

```
Mooshimeter/
├── main.py                 # Terminal interface application
├── requirements.txt        # Python dependencies
├── README.md              # This file
├── Makefile               # Build automation (cross-platform)
│
├── src/                   # Core modules
│   ├── __init__.py
│   ├── ble_adapter.py     # BLE communication (using Bleak)
│   ├── mooshimeter.py     # Mooshimeter protocol implementation
│   ├── config_node.py     # Configuration tree handling
│   ├── byte_pack.py       # Binary data utilities
│   └── uuid_utils.py      # UUID helper functions
│
```

## Architecture

### Modular Design

The code is organized into distinct layers:

1. **BLE Layer** (`ble_adapter.py`)
   - Cross-platform Bluetooth Low Energy communication
   - Uses `bleak` library (WinRT on Windows, BlueZ on Linux, CoreBluetooth on macOS)
   - Provides async interface for device scanning and connections

2. **Protocol Layer** (`mooshimeter.py`)
   - Mooshimeter-specific protocol implementation
   - Configuration tree parsing and command handling
   - Channel measurement and data callbacks
   - Independent of BLE implementation

3. **Utility Modules**
   - `uuid_utils.py`: UUID conversion and handling
   - `byte_pack.py`: Binary data packing/unpacking with struct formats
   - `config_node.py`: Configuration tree structure and traversal

4. **Application Layer** (`main.py`)
   - Terminal user interface with ANSI color support
   - Keyboard input handling (Windows: msvcrt, Linux/Mac: termios)
   - Display refresh and update management
   - CSV data logging

### Technical Details

**Configuration Tree:**
The Mooshimeter uses a hierarchical configuration system accessed via BLE. The tree structure includes:
- `SHARED`: Shared measurement settings (mode selection)
- `CH1`: Channel 1 settings (current/resistance ranges)
- `CH2`: Channel 2 settings (voltage ranges)
- `SAMPLING`: Sample rate and depth configuration

**Key Discoveries:**
- Resistance ranging uses `CH1:RANGE_I` (not SHARED commands)
- Current mode only supports 10A range on hardware
- Voltage supports 60V and 600V ranges via `CH2:RANGE_I`
- ANSI escape codes (`\033[K`) required for proper display clearing on Windows

## Building Executables

### Windows

The Makefile auto-detects Windows and includes necessary WinRT modules:

```bash
make build          # Creates dist/mooshimeter.exe
make build-dir      # Creates directory-based dist (faster startup)
make clean          # Remove build artifacts
make run            # Run the built executable
```

**Hidden imports included for Windows:**
- `winrt.windows.foundation.collections`
- `winrt.windows.devices.bluetooth`
- `winrt.windows.devices.bluetooth.advertisement`
- `winrt.windows.devices.bluetooth.genericattributeprofile`
- `winrt.windows.devices.enumeration`
- `winrt.windows.storage.streams`
- `msvcrt` (keyboard input)

### Linux

On Linux, PyInstaller automatically uses BlueZ backend (no WinRT modules needed):

```bash
make build          # Creates dist/mooshimeter
make build-linux    # Explicit Linux build
```

## Troubleshooting

### Bluetooth Connection Issues

**Device not found:**
1. Ensure Bluetooth is enabled on your computer
2. Make sure the Mooshimeter is powered on (check battery)
3. Try running with `-v` flag for verbose output: `python main.py -v`
4. Increase scan time if needed (default: 5 seconds)

**Connection drops:**
- Check battery level on Mooshimeter
- Reduce distance between device and computer
- Minimize interference from other Bluetooth devices
- Check RSSI value in display (should be > -80 dBm for stable connection)

### Build Issues

**Windows - Missing WinRT modules:**
```bash
make clean          # Clean old build
make build          # Rebuild with correct imports
```

**PyInstaller errors:**
```bash
pip install --upgrade pyinstaller bleak
```

### Display Issues

**Corrupted or flickering display:**
- Try running in a different terminal emulator
- Disable terminal transparency/blur effects
- Use verbose mode to see without cursor positioning: `python main.py -v`

**Colors not showing:**
- Enable ANSI color support in your terminal
- On Windows, use Windows Terminal or enable VT100 in cmd.exe

## Performance

- **Display refresh rate:** 10 Hz (100ms interval)
- **Sample rate:** Configurable 125-8000 Hz
- **BLE notification processing:** Asynchronous with event loop
- **Measurement latency:** < 50ms (BLE transmission)
- **Display update latency:** ~100ms (limited by refresh rate)

## Dependencies

- **bleak** (>=0.21.0): Cross-platform BLE library
  - Windows: Uses Windows Runtime (WinRT) APIs
  - Linux: Uses BlueZ D-Bus APIs
  - macOS: Uses CoreBluetooth framework
- **asyncio**: Asynchronous I/O (Python standard library)
- **select/termios**: Non-blocking keyboard input on Unix (Python standard library)
- **msvcrt**: Non-blocking keyboard input on Windows (Python standard library)
- **struct**: Binary data packing (Python standard library)

### Optional Dependencies

- **pyinstaller**: For building standalone executables

## Development

### Running in Development Mode

```bash
# Normal mode
python main.py

# Verbose mode with debug output
python main.py -v
```

### Technical Reference

**Channel Mapping** (`SHARED:CHOOSER`):
- `0` - Auxiliary Voltage
- `1` - Resistance
- `2` - Diode

**CH1 Mappings** (`CH1:MAPPING`):
- `0` - Current
- `1` - Temperature
- `2` - Shared (Resistance/Diode)

**CH2 Mappings** (`CH2:MAPPING`):
- `0` - Voltage
- `1` - Temperature  
- `2` - Shared (Resistance/Diode)

**Current Ranges** (`CH1:RANGE_I`):
- `0` - 10A (fixed, only available range)

**Resistance Ranges** (`CH1:RANGE_I` when in resistance mode):
- `0` - 1 kΩ
- `1` - 10 kΩ
- `2` - 100 kΩ
- `3` - 1 MΩ
- `4` - 10 MΩ

**Voltage Ranges** (`CH2:RANGE_I`):
- `0` - 60V range
- `1` - 600V range

**Sample Rate** (`SAMPLING:RATE`):
- `0` - 125 Hz
- `1` - 250 Hz
- `2` - 500 Hz
- `3` - 1000 Hz
- `4` - 2000 Hz
- `5` - 4000 Hz
- `6` - 8000 Hz

**Sample Depth** (`SAMPLING:DEPTH`):
- `0` - 32 samples
- `1` - 64 samples
- `2` - 128 samples
- `3` - 256 samples

## Known Limitations

1. **Current ranging:** Only 10A range available (hardware limitation)
2. **Multiple devices:** Currently connects to strongest signal only
3. **Simultaneous modes:** Can't measure current and resistance on same channel

## License

See LICENSE.txt for details.

## Credits

Based on original Mooshimeter Python interface, modernized with:
- Native BLE support via Bleak
- Python 3 compatibility
- Modular architecture
- Cross-platform design
- Enhanced terminal interface
- Real-time interactive controls
- Data logging capabilities

## Contributing

Contributions welcome! Areas for improvement:
- GUI interface (PyQt/Tkinter)
- Multi-device support
- Additional measurement modes
- Data analysis tools
- Configuration presets
- Calibration support

## Version History

- **v2.0** - Complete rewrite with modern features (2026)
  - Native BLE support via Bleak (no BLED112 dongle)
  - Interactive terminal interface with keyboard controls
  - Real-time display with 10Hz refresh rate
  - Data logging to CSV
  - Resistance ranging (1kΩ - 10MΩ)
  - Overload detection (OVLD indicator)
  - PyInstaller executable support
  - Cross-platform (Windows/Linux/macOS)
  - Python 3.7+ only

- **v1.0** - Original implementation (see `https://github.com/mooshim/Mooshimeter-PythonAPI`)
  - BLED112 dongle required
  - Python 2/3 compatible
  - Basic measurements only
