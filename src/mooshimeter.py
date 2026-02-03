"""
Mooshimeter Protocol Implementation - Device communication and control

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

MODIFIED from original Mooshimeter.py

Changes from original:
- Modernized for Python 3.7+ (removed Python 2 compatibility)
- Uses async/await pattern instead of callbacks
- Integrated with Bleak BLE adapter
- Simplified configuration tree handling
- Added verbose mode for debugging
- Improved notification handling and aggregation
- Better error handling and reporting
"""
import asyncio
import binascii
from typing import Optional, Callable

from .uuid_utils import UUID
from .byte_pack import BytePack, UnderflowException
from .config_node import ConfigNode, ConfigTree, NodeType
from .ble_adapter import BLEPeripheral


class MooshimeterUUIDs:
    """Standard UUIDs for Mooshimeter device."""
    METER_SERVICE = UUID("1BC5FFA0-0200-62AB-E411-F254E005DBD4")
    METER_SERIN = UUID("1BC5FFA1-0200-62AB-E411-F254E005DBD4")
    METER_SEROUT = UUID("1BC5FFA2-0200-62AB-E411-F254E005DBD4")
    
    OAD_SERVICE_UUID = UUID("1BC5FFC0-0200-62AB-E411-F254E005DBD4")
    OAD_IMAGE_IDENTIFY = UUID("1BC5FFC1-0200-62AB-E411-F254E005DBD4")
    OAD_IMAGE_BLOCK = UUID("1BC5FFC2-0200-62AB-E411-F254E005DBD4")
    OAD_REBOOT = UUID("1BC5FFC3-0200-62AB-E411-F254E005DBD4")


def build_initial_tree():
    """
    Build initial configuration tree (minimal structure).
    Full tree is loaded from device.
    """
    NF = ConfigNode
    NP = NodeType.PLAIN
    root = NF(NP, children=[
        NF(NP, 'ADMIN', children=[
            NF(NodeType.VAL_U32, 'CRC32'),
            NF(NodeType.VAL_BIN, 'TREE'),
            NF(NodeType.VAL_STR, 'DIAGNOSTIC')
        ]),
    ])
    tree = ConfigTree(root)
    tree.assign_short_codes()
    return tree


class Mooshimeter:
    """Mooshimeter DMM device interface."""
    
    def __init__(self, peripheral: BLEPeripheral):
        """
        Initialize Mooshimeter device.
        
        Args:
            peripheral: Connected BLE peripheral
        """
        self.peripheral = peripheral
        self.seq_n = 0
        self.aggregate = []
        self.verbose = False  # Can be set from outside for debug output
        
        # Initial tree (will be expanded when we load from device)
        self.tree = build_initial_tree()
        self.code_list = self.tree.get_short_code_list()
        
        # Setup tree expansion handler
        node = self.tree.get_node_at_longname('ADMIN:TREE')
        if node:
            def expand_received_tree(meter, payload):
                payload_bytes = bytes(payload)
                self.tree.unpack(payload_bytes)
                self.code_list = self.tree.get_short_code_list()
                # Calculate CRC32
                crc_node = self.tree.get_node_at_longname('ADMIN:CRC32')
                if crc_node:
                    crc_node.value = binascii.crc32(payload_bytes) & 0xFFFFFFFF
                print("Configuration tree loaded")
            
            node.notification_handler = expand_received_tree
        
        # Channel readings
        self.ch1_value = None
        self.ch2_value = None
        
        # Sample rate and settings
        self.sample_rate = None
        self.sample_depth = None
    
    async def connect(self):
        """Connect to the Mooshimeter and setup notifications."""
        if not self.peripheral.connected:
            await self.peripheral.connect()
        
        # Enable notifications on SEROUT
        await self.peripheral.enable_notifications(
            MooshimeterUUIDs.METER_SEROUT,
            self._handle_notification
        )
        print("Notifications enabled")
    
    async def disconnect(self):
        """Disconnect from the Mooshimeter."""
        await self.peripheral.disconnect()
    
    def _handle_notification(self, data: bytes):
        """
        Handle incoming notifications from device.
        
        Args:
            data: Raw notification data
        """
        try:
            if self.verbose:
                print(f"\n[DEBUG] Received notification: {len(data)} bytes")
            
            b = BytePack(data)
            seq_n = b.get(1) & 0xFF
            
            # Check sequence number
            if self.seq_n != 0 and seq_n != (self.seq_n + 1) % 0x100:
                if self.verbose:
                    print(f"[DEBUG] Sequence jump: {self.seq_n} -> {seq_n}")
            
            self.seq_n = seq_n
            
            # Add remaining bytes to aggregate
            self.aggregate.extend(b.get_bytes())
            
            if self.verbose:
                print(f"[DEBUG] Aggregate size: {len(self.aggregate)} bytes")
            
            # Try to interpret the aggregate
            self._interpret_aggregate()
        except Exception as e:
            # Print notification errors for debugging
            print(f"\n[ERROR] Notification handler error: {e}")
            import traceback
            traceback.print_exc()
    
    def _interpret_aggregate(self):
        """Interpret aggregated message data."""
        while len(self.aggregate) > 0:
            try:
                b = BytePack(self.aggregate)
                shortcode = b.get()
                
                try:
                    node = self.code_list[shortcode]
                except KeyError:
                    if self.verbose:
                        print(f'Received unrecognized shortcode: {shortcode}')
                    return
                
                # Handle different node types
                if node.ntype == NodeType.PLAIN:
                    pass  # No data
                elif node.ntype == NodeType.CHOOSER:
                    value = b.get(1)
                    node.notification_handler(self, value)
                elif node.ntype == NodeType.LINK:
                    pass  # No data
                elif node.ntype == NodeType.VAL_U8:
                    value = b.get(1)
                    node.notification_handler(self, value)
                elif node.ntype == NodeType.VAL_U16:
                    value = b.get(2)
                    node.notification_handler(self, value)
                elif node.ntype == NodeType.VAL_U32:
                    value = b.get(4)
                    node.notification_handler(self, value)
                elif node.ntype == NodeType.VAL_S8:
                    value = b.get(1, signed=True)
                    node.notification_handler(self, value)
                elif node.ntype == NodeType.VAL_S16:
                    value = b.get(2, signed=True)
                    node.notification_handler(self, value)
                elif node.ntype == NodeType.VAL_S32:
                    value = b.get(4, signed=True)
                    node.notification_handler(self, value)
                elif node.ntype == NodeType.VAL_STR:
                    expecting_bytes = b.get(2)
                    if b.get_bytes_remaining() < expecting_bytes:
                        return  # Wait for more data
                    value = b.get_bytes(expecting_bytes)
                    node.notification_handler(self, value)
                elif node.ntype == NodeType.VAL_BIN:
                    expecting_bytes = b.get(2)
                    if b.get_bytes_remaining() < expecting_bytes:
                        return  # Wait for more data
                    value = b.get_bytes(expecting_bytes)
                    node.notification_handler(self, value)
                elif node.ntype == NodeType.VAL_FLT:
                    value = b.get(4, t=float)
                    node.notification_handler(self, value)
                
                # Remove processed bytes from aggregate
                self.aggregate = self.aggregate[b.i:]
                
            except UnderflowException:
                # Packet split across multiple BLE events, wait for more data
                return
            except Exception as e:
                # Debug: Print any errors during interpretation
                if self.verbose:
                    print(f"Error interpreting data: {e}")
                    import traceback
                    traceback.print_exc()
                return
    
    async def send_command(self, cmd: str):
        """
        Send command to Mooshimeter.
        
        Args:
            cmd: Command string (e.g., "SAMPLING:RATE 0" or "ADMIN:TREE")
        """
        if not isinstance(cmd, str):
            return
        
        # Debug log for resistance commands
        if 'RESISTANCE' in cmd:
            print(f"[DEBUG] send_command called with: {cmd}")
        
        # Parse command and payload
        try:
            node_str, payload_str = cmd.split(' ', 1)
        except ValueError:
            node_str = cmd
            payload_str = None
        
        node = self.tree.get_node_at_longname(node_str)
        if node is None:
            if self.verbose or 'RESISTANCE' in node_str:
                print(f'[ERROR] Node {node_str} not found in config tree!')
            return
        
        if node.code == -1:
            if self.verbose:
                print('This command does not have a value associated.')
                print('Children of this command:')
                self.tree.enumerate(node)
            return
        
        # Build command packet
        b = BytePack()
        
        if not payload_str:
            # Read request
            b.put(node.code)
        else:
            # Write request
            b.put(node.code + 0x80)
            
            if node.ntype == NodeType.PLAIN or node.ntype == NodeType.LINK:
                if self.verbose:
                    print("This command doesn't accept a payload")
                return
            elif node.ntype == NodeType.CHOOSER:
                b.put(int(payload_str))
            elif node.ntype == NodeType.VAL_U8 or node.ntype == NodeType.VAL_S8:
                b.put(int(payload_str), 1)
            elif node.ntype == NodeType.VAL_U16 or node.ntype == NodeType.VAL_S16:
                b.put(int(payload_str), 2)
            elif node.ntype == NodeType.VAL_U32 or node.ntype == NodeType.VAL_S32:
                b.put(int(payload_str), 4)
            elif node.ntype == NodeType.VAL_STR:
                b.put(len(payload_str), 2)
                b.put([ord(c) for c in payload_str])
            elif node.ntype == NodeType.VAL_BIN:
                if self.verbose:
                    print("Binary payload not supported in command string")
                return
            elif node.ntype == NodeType.VAL_FLT:
                b.put(float(payload_str))
        
        # Debug logging for resistance range changes
        if self.verbose and 'RESISTANCE' in node_str:
            print(f"[DEBUG] Sending command: {cmd} (node code: {node.code}, payload: {payload_str})")
        
        # Send command
        await self._send_to_meter(b.bytes)
    
    async def _send_to_meter(self, payload: list):
        """
        Send raw payload to meter.
        
        Args:
            payload: List of bytes to send
        """
        if len(payload) > 19:
            raise Exception("Payload too long (max 19 bytes)")
        
        # Add sequence number
        b = BytePack()
        b.put(0)  # Sequence number (not used for sending)
        b.put(payload)
        
        # Write to SERIN characteristic
        await self.peripheral.write_characteristic(
            MooshimeterUUIDs.METER_SERIN,
            bytes(b.bytes)
        )
    
    async def load_tree(self):
        """Load full configuration tree from device."""
        print("Loading configuration tree...")
        await self.send_command('ADMIN:TREE')
        # Wait for tree to load and be processed
        await asyncio.sleep(2.0)
        # Tree loaded message is printed in notification handler
    
    async def unlock(self):
        """Unlock the meter by writing correct CRC32."""
        crc_node = self.tree.get_node_at_longname('ADMIN:CRC32')
        if crc_node and crc_node.value is not None:
            await self.send_command(f'ADMIN:CRC32 {crc_node.value}')
            print("Meter unlocked")
    
    def attach_callback(self, node_path: str, callback: Optional[Callable] = None):
        """
        Attach callback to a configuration node.
        
        Args:
            node_path: Path to node (e.g., "CH1:VALUE")
            callback: Callback function(meter, value)
        """
        node = self.tree.get_node_at_longname(node_path)
        if node is None:
            if self.verbose:
                print(f'Could not find node at {node_path}')
            return
        
        if callback is None:
            def do_nothing(meter, val):
                pass
            callback = do_nothing
        
        node.notification_handler = callback
    
    def __str__(self):
        """String representation."""
        return f"Mooshimeter({self.peripheral.address})"
