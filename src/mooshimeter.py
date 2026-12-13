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
import zlib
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


# The meter disconnects after 20 s without hearing from the host; the
# official apps send PCB_VERSION every 10 s
KEEPALIVE_INTERVAL = 10.0

# Longest STR/BIN value we accept. The largest real ones are a CH1/CH2:BUF
# sample buffer (256 samples x 3 bytes) and the config tree (~430 bytes).
# After a lost packet the parser can misread a length; without a limit it
# would wait for up to 65535 bytes that never come, freezing all readings.
_MAX_LENGTH = {
    NodeType.VAL_STR: 256,
    NodeType.VAL_BIN: 1024,
}

# Seconds a write may take before the link counts as lost. Without a limit a
# write that's never answered holds the write lock (and every command behind
# it) until the Bluetooth stack drops the link, about 30 s later.
WRITE_TIMEOUT = 5.0

# Sentinel for node types that carry no value
_NO_VALUE = object()

# (size in bytes, signed) for integer-valued node types
_INT_FORMATS = {
    NodeType.CHOOSER: (1, False),
    NodeType.VAL_U8: (1, False),
    NodeType.VAL_U16: (2, False),
    NodeType.VAL_U32: (4, False),
    NodeType.VAL_S8: (1, True),
    NodeType.VAL_S16: (2, True),
    NodeType.VAL_S32: (4, True),
}


class Mooshimeter:
    """Mooshimeter DMM device interface."""
    
    def __init__(self, peripheral: BLEPeripheral):
        """
        Initialize Mooshimeter device.
        
        Args:
            peripheral: Connected BLE peripheral
        """
        self.peripheral = peripheral
        self.seq_n = -1  # Last received sequence number; -1 until the first packet
        self.send_seq_n = 0  # Sequence number for the next packet we send
        # One write at a time: bleak (CoreBluetooth) tracks a single pending
        # write per characteristic, so overlapping writes would hang
        self._write_lock = asyncio.Lock()
        self._keepalive_task = None
        # Called with the exception if a keep-alive write fails
        self.on_keepalive_error: Optional[Callable[[Exception], None]] = None
        self.aggregate = []
        # True after a lost packet until a message decodes: the buffer may
        # start mid-message, see _interpret_aggregate
        self._resyncing = False
        self.verbose = False  # Can be set from outside for debug output
        # Set when the full config tree has been received and unpacked
        self.tree_loaded = asyncio.Event()
        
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
                meter.tree_loaded.set()
            
            node.notification_handler = expand_received_tree
        
        # Channel readings
        self.ch1_value = None
        self.ch2_value = None
        
        # Sample rate and settings
        self.sample_rate = None
        self.sample_depth = None
    
    async def connect(self, timeout: float = 30.0):
        """Connect to the Mooshimeter and setup notifications.

        Raises ConnectionError if the BLE connection can't be made within
        timeout seconds.
        """
        if not self.peripheral.connected and not await self.peripheral.connect(timeout):
            raise ConnectionError(f"Could not connect to {self.peripheral.name}")
        
        # Enable notifications on SEROUT
        await self.peripheral.enable_notifications(
            MooshimeterUUIDs.METER_SEROUT,
            self._handle_notification
        )
        print("Notifications enabled")
    
    async def disconnect(self):
        """Disconnect from the Mooshimeter."""
        if self._keepalive_task is not None:
            self._keepalive_task.cancel()
            self._keepalive_task = None
        await self.peripheral.disconnect()
    
    async def _keepalive(self):
        """Send PCB_VERSION every KEEPALIVE_INTERVAL seconds while connected."""
        while self.peripheral.connected:
            await asyncio.sleep(KEEPALIVE_INTERVAL)
            try:
                await self.send_command('PCB_VERSION')
            except Exception as e:
                if self.on_keepalive_error:
                    self.on_keepalive_error(e)
    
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
            if self.seq_n != -1 and seq_n != (self.seq_n + 1) % 0x100:
                if self.verbose:
                    print(f"[DEBUG] Sequence jump: {self.seq_n} -> {seq_n}, dropping partial data")
                # A packet was lost; any partial message is now corrupt, and
                # this packet may start mid-message (see _interpret_aggregate)
                self.aggregate = []
                self._resyncing = True
            
            self.seq_n = seq_n
            
            # Add remaining bytes to aggregate
            self.aggregate.extend(b.get_bytes())
            
            if self.verbose:
                print(f"[DEBUG] Aggregate size: {len(self.aggregate)} bytes")
            
            # Try to interpret the aggregate
            if self.tree_loaded.is_set():
                self._interpret_aggregate()
            else:
                self._scan_for_tree()
        except Exception as e:
            # Print notification errors for debugging
            print(f"\n[ERROR] Notification handler error: {e}")
            import traceback
            traceback.print_exc()
    
    @property
    def _tree_node(self):
        return self.tree.get_node_at_longname('ADMIN:TREE')

    @staticmethod
    def _tree_start(data, i, code):
        """Whether data[i:] starts an ADMIN:TREE reply: its shortcode, a
        plausible length and a zlib header (the tree is zlib-compressed).
        None if there aren't enough bytes yet to tell."""
        if len(data) - i < 5:
            return None
        length = data[i + 1] | data[i + 2] << 8
        cmf, flg = data[i + 3], data[i + 4]
        return (data[i] == code and 0 < length <= _MAX_LENGTH[NodeType.VAL_BIN]
                and cmf & 0x0F == 8 and (cmf << 8 | flg) % 31 == 0)

    def _scan_for_tree(self):
        """Find the config tree reply in the aggregate, before the tree is loaded.

        Until then the tree is the only message that matters, and a reply
        can be late, split, or follow an abandoned partial one (see
        load_tree). So instead of parsing the stream from wherever it
        stands, look for a reply's signature (_tree_start): bytes before
        one are dropped, and a candidate that doesn't decompress is
        skipped a byte at a time, so a reply behind a stale one is found.
        """
        node = self._tree_node
        data, i = self.aggregate, 0
        while True:
            while (start := self._tree_start(data, i, node.code)) is False:
                i += 1
            length = data[i + 1] | data[i + 2] << 8 if start else 0
            if start is None or len(data) < i + 3 + length:
                self.aggregate = data[i:]  # Wait for the rest
                return
            payload = data[i + 3:i + 3 + length]
            try:
                zlib.decompress(bytes(payload))
            except zlib.error:
                i += 1
                continue
            self.aggregate = data[i + 3 + length:]
            node.notification_handler(self, payload)
            self._interpret_aggregate()
            return

    def _interpret_aggregate(self):
        """Interpret aggregated message data.

        Each message is a shortcode followed by a value whose size depends on
        the node type. A message is decoded completely and its bytes consumed
        before its handler runs, so a failing handler can't leave its bytes
        stuck in the buffer.
        """
        while len(self.aggregate) > 0:
            b = BytePack(self.aggregate)
            try:
                node = self.code_list.get(b.get())
                if node is None:
                    # Unknown message length, so resync by dropping everything
                    if self.verbose:
                        print(f'Received unrecognized shortcode: {self.aggregate[0]}, dropping buffer')
                    self.aggregate = []
                    return
                if node is self._tree_node:
                    # Only requested before the tree loaded: a late stray tail
                    # of a reply, read as a long message, would swallow the
                    # readings behind it. Accept only a real reply's start.
                    start = self._tree_start(self.aggregate, 0, node.code)
                    if start is None:
                        return  # Wait for more data
                    if not start:
                        if self.verbose:
                            print('ADMIN:TREE without a zlib header, dropping buffer')
                        self.aggregate = []
                        return
                value = self._decode_value(node, b)
            except UnderflowException:
                if self._resyncing and node.ntype in (NodeType.VAL_STR, NodeType.VAL_BIN):
                    # After a lost packet the start may be mid-message, read
                    # as a long string or buffer: waiting for its length
                    # would swallow the readings behind it. Drop it instead.
                    if self.verbose:
                        print("Incomplete string/buffer right after a lost packet, dropping buffer")
                    self.aggregate = []
                return  # Message split across BLE packets; wait for more data
            except Exception as e:
                # Undecodable data: drop it all, or every later notification
                # would fail on the same bytes
                if self.verbose:
                    print(f"Error interpreting data: {e}, dropping buffer")
                self.aggregate = []
                return
            
            self.aggregate = self.aggregate[b.i:]
            self._resyncing = False
            if value is _NO_VALUE:
                continue
            try:
                node.notification_handler(self, value)
            except Exception as e:
                if self.verbose:
                    print(f"Error in handler for {node.get_long_name(sep=':')}: {e}")
                    import traceback
                    traceback.print_exc()
    
    @staticmethod
    def _decode_value(node, b: BytePack):
        """Read one value of the node's type from b.

        Raises UnderflowException if the message isn't complete yet.
        """
        if node.ntype in (NodeType.PLAIN, NodeType.LINK):
            return _NO_VALUE
        if node.ntype in _INT_FORMATS:
            size, signed = _INT_FORMATS[node.ntype]
            return b.get(size, signed=signed)
        if node.ntype == NodeType.VAL_FLT:
            return b.get(4, t=float)
        if node.ntype in (NodeType.VAL_STR, NodeType.VAL_BIN):
            length = b.get(2)
            if length > _MAX_LENGTH[node.ntype]:
                raise ValueError(f"Implausible {node.ntype} length {length}, probably a misread")
            if b.get_bytes_remaining() < length:
                raise UnderflowException()
            # get_bytes(0) means "all remaining", so handle empty values explicitly
            return b.get_bytes(length) if length else []
        raise ValueError(f"Unknown node type {node.ntype}")
    
    async def send_command(self, cmd: str):
        """
        Send command to Mooshimeter.
        
        Args:
            cmd: Command string, e.g. "SAMPLING:RATE 0", "CH1:MAPPING SHARED"
                (a chooser takes an index or a child name) or "ADMIN:TREE"
        """
        if not isinstance(cmd, str):
            return
        
        if self.verbose:
            print(f"[DEBUG] send_command called with: {cmd}")
        
        # Parse command and payload
        try:
            node_str, payload_str = cmd.split(' ', 1)
        except ValueError:
            node_str = cmd
            payload_str = None
        
        node = self.tree.get_node_at_longname(node_str)
        if node is None:
            if self.verbose:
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
            elif node.ntype in _INT_FORMATS:
                size, _ = _INT_FORMATS[node.ntype]
                if node.ntype == NodeType.CHOOSER and not payload_str.isdigit():
                    # A chooser also accepts a child name, e.g. "CH1:MAPPING SHARED"
                    choice = next((c for c in node.children if c.name == payload_str.upper()), None)
                    if choice is None:
                        print(f'[ERROR] {node_str} has no choice {payload_str}')
                        return
                    b.put(choice.get_index(), size)
                else:
                    b.put(int(payload_str), size)
            elif node.ntype == NodeType.VAL_STR:
                b.put(len(payload_str), 2)
                b.put([ord(c) for c in payload_str])
            elif node.ntype == NodeType.VAL_BIN:
                if self.verbose:
                    print("Binary payload not supported in command string")
                return
            elif node.ntype == NodeType.VAL_FLT:
                b.put(float(payload_str))
        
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
        
        # Prefix a sequence number that counts up per packet, as the official
        # Android and iOS apps do, so the meter can tell packets apart
        async with self._write_lock:
            b = BytePack()
            b.put(self.send_seq_n)
            b.put(payload)
            self.send_seq_n = (self.send_seq_n + 1) & 0xFF
            
            # Write to SERIN characteristic
            try:
                await asyncio.wait_for(
                    self.peripheral.write_characteristic(MooshimeterUUIDs.METER_SERIN, bytes(b.bytes)),
                    WRITE_TIMEOUT)
            except asyncio.TimeoutError:
                # Drop the link: the client's reconnect loop takes over
                await self.peripheral.disconnect()
                raise ConnectionError(f"No answer to a write within {WRITE_TIMEOUT:g} s; link dropped")
    
    async def load_tree(self, timeout: float = 5.0, attempts: int = 3):
        """Load full configuration tree from device.

        A timed-out reply may still be arriving when the request is
        repeated; _scan_for_tree finds whichever reply completes first.
        """
        print("Loading configuration tree...")
        self.tree_loaded.clear()
        for attempt in range(1, attempts + 1):
            await self.send_command('ADMIN:TREE')
            try:
                await asyncio.wait_for(self.tree_loaded.wait(), timeout)
                return
            except asyncio.TimeoutError:
                print(f"Configuration tree not received (attempt {attempt}/{attempts})")
        raise RuntimeError("Configuration tree not received from meter")

    async def unlock(self):
        """Unlock the meter by writing correct CRC32."""
        crc_node = self.tree.get_node_at_longname('ADMIN:CRC32')
        if crc_node is None or crc_node.value is None:
            raise RuntimeError("Cannot unlock meter: configuration tree CRC missing")
        await self.send_command(f'ADMIN:CRC32 {crc_node.value}')
        print("Meter unlocked")
        # Like the official apps, keep the link alive from here on
        if self._keepalive_task is None or self._keepalive_task.done():
            self._keepalive_task = asyncio.create_task(self._keepalive())
    
    def attach_callback(self, node_path: str, callback: Optional[Callable] = None):
        """
        Attach callback to a configuration node.
        
        Args:
            node_path: Path to node (e.g., "CH1:VALUE")
            callback: Callback function(meter, value)
        """
        node = self.tree.get_node_at_longname(node_path)
        if node is None:
            print(f'[ERROR] Could not find node at {node_path}; its readings will not update')
            return
        
        if callback is None:
            def do_nothing(meter, val):
                pass
            callback = do_nothing
        
        node.notification_handler = callback
    
    def __str__(self):
        """String representation."""
        return f"Mooshimeter({self.peripheral.address})"
