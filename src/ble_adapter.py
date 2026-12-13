#!/usr/bin/env python3

"""
BLE Adapter - Cross-platform Bluetooth Low Energy communication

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

NEW FILE - Replaces BGWrapper.py with modern Bleak library.

Changes from original:
- Uses Bleak instead of BLED112 dongle (BGWrapper.py)
- Async/await pattern throughout
- Native platform BLE (WinRT/BlueZ/CoreBluetooth)
- Simplified API with better error handling
- No external hardware dependencies
"""
import asyncio
from typing import Optional, List, Callable, Dict
from bleak import BleakScanner, BleakClient
from bleak.backends.device import BLEDevice
from bleak.backends.characteristic import BleakGATTCharacteristic

from .uuid_utils import UUID


# Seconds to wait for a disconnect. On a wedged link it may never complete;
# the client gives up on the link either way.
DISCONNECT_TIMEOUT = 2.0

# Seconds a GATT read, write or notification setup may take before the link
# counts as lost. Without a limit a call that's never answered blocks every
# caller behind it until the Bluetooth stack drops the link, about 30 s later.
GATT_TIMEOUT = 5.0


class BLEPeripheral:
    """Represents a BLE peripheral device."""
    
    def __init__(self, device: BLEDevice, advertisement_data=None):
        """
        Initialize BLE peripheral.
        
        Args:
            device: BleakDevice instance
            advertisement_data: Advertisement data from scan
        """
        self.device = device
        self.address = device.address
        self.name = device.name or "Unknown"
        self.rssi = advertisement_data.rssi if advertisement_data else -100
        self.ad_services = []
        
        # Parse advertised service UUIDs
        if advertisement_data and advertisement_data.service_uuids:
            self.ad_services = [UUID(uuid) for uuid in advertisement_data.service_uuids]
        
        self.client: Optional[BleakClient] = None
        self.connected = False
        self._disconnect_requested = False
        self.characteristics: Dict[str, BleakGATTCharacteristic] = {}
        self.notify_callbacks: Dict[str, Callable] = {}
    
    async def connect(self, timeout: float = 30.0) -> bool:
        """
        Connect to the peripheral.
        
        Args:
            timeout: Connect timeout in seconds
        
        Returns:
            True if connected successfully
        """
        try:
            # On Windows, a longer timeout can help prevent premature disconnects
            self.client = BleakClient(self.device, timeout=timeout, disconnected_callback=self._on_disconnect)
            self._disconnect_requested = False
            await self.client.connect()
            self.connected = True
            
            # Discover characteristics
            for service in self.client.services:
                for char in service.characteristics:
                    self.characteristics[char.uuid] = char
            
            print(f"Connected to {self.name} ({self.address})")
            return True
        except Exception as e:
            print(f"Failed to connect: {e}")
            self.connected = False
            return False
    
    def _on_disconnect(self, client):
        """Callback when device disconnects."""
        self.connected = False
        if not self._disconnect_requested:
            print(f"\n[BLE] Device {self.name} disconnected unexpectedly!")
    
    async def disconnect(self):
        """Disconnect from the peripheral, waiting at most DISCONNECT_TIMEOUT.

        Also when connected is False: a connect whose service discovery
        failed leaves the OS link up, and the meter, connected to us, would
        not advertise for the next attempt. (bleak returns at once if
        there's no link.)
        """
        if self.client is None:
            return
        self._disconnect_requested = True
        was_connected, self.connected = self.connected, False
        try:
            await asyncio.wait_for(self.client.disconnect(), DISCONNECT_TIMEOUT)
        except Exception as e:
            message = f"Disconnect from {self.name} failed: {e}"
        else:
            message = f"Disconnected from {self.name}"
        if was_connected:
            print(message)

    async def _gatt(self, what: str, call):
        """Await a GATT call, at most GATT_TIMEOUT seconds. On a timeout,
        drop the link (so the client's reconnect loop takes over) and
        raise ConnectionError."""
        try:
            return await asyncio.wait_for(call, GATT_TIMEOUT)
        except asyncio.TimeoutError:
            await self.disconnect()
            raise ConnectionError(f"No answer to a {what} within {GATT_TIMEOUT:g} s; link dropped")
    
    def _rssi_reader(self):
        """The backend's RSSI read for a live connection, or None.

        Only bleak's CoreBluetooth backend (macOS) has one. It's a private
        attribute, so a bleak upgrade may remove it.
        """
        return getattr(getattr(self.client, '_backend', None), 'get_rssi', None)

    @property
    def can_read_rssi(self) -> bool:
        """True if RSSI can be refreshed while connected."""
        return self._rssi_reader() is not None

    async def update_rssi(self, timeout: float = 2.0) -> int:
        """
        Read the RSSI of the connected peripheral.

        A connected peripheral usually stops advertising, so scanning can't
        refresh RSSI. Where the bleak backend supports reading RSSI from the
        connection (CoreBluetooth on macOS), use that; otherwise keep the
        last known value.

        Returns:
            Current (or last known) RSSI value in dBm
        """
        get_rssi = self._rssi_reader()
        if get_rssi is None or not self.connected:
            return self.rssi
        try:
            self.rssi = int(await asyncio.wait_for(get_rssi(), timeout))
        except Exception:
            pass  # Keep last known value
        return self.rssi
    
    async def read_characteristic(self, uuid: UUID) -> bytes:
        """
        Read value from a characteristic.
        
        Args:
            uuid: Characteristic UUID
            
        Returns:
            Bytes read from characteristic
        """
        if not self.connected:
            raise RuntimeError("Not connected")
        
        char_uuid = uuid.as_string()
        value = await self._gatt('read', self.client.read_gatt_char(char_uuid))
        return bytes(value)
    
    async def write_characteristic(self, uuid: UUID, data: bytes, response: bool = True):
        """
        Write value to a characteristic.
        
        Args:
            uuid: Characteristic UUID
            data: Data to write
            response: Wait for write response
        """
        if not self.connected:
            raise RuntimeError("Not connected")
        
        char_uuid = uuid.as_string()
        await self._gatt('write', self.client.write_gatt_char(char_uuid, data, response=response))
    
    async def enable_notifications(self, uuid: UUID, callback: Callable[[bytes], None]):
        """
        Enable notifications for a characteristic.
        
        Args:
            uuid: Characteristic UUID
            callback: Callback function for notifications
        """
        if not self.connected:
            raise RuntimeError("Not connected")
        
        char_uuid = uuid.as_string()
        
        # Wrap callback to convert sender parameter
        def notification_handler(sender: BleakGATTCharacteristic, data: bytearray):
            callback(bytes(data))
        
        self.notify_callbacks[char_uuid] = notification_handler
        await self._gatt('notification setup', self.client.start_notify(char_uuid, notification_handler))
    
    async def disable_notifications(self, uuid: UUID):
        """
        Disable notifications for a characteristic.
        
        Args:
            uuid: Characteristic UUID
        """
        if not self.connected:
            raise RuntimeError("Not connected")
        
        char_uuid = uuid.as_string()
        await self.client.stop_notify(char_uuid)
        if char_uuid in self.notify_callbacks:
            del self.notify_callbacks[char_uuid]
    
    def __str__(self):
        """String representation."""
        services = ', '.join([str(s) for s in self.ad_services])
        return f"{self.name} ({self.address}) RSSI: {self.rssi} dBm, Services: [{services}]"
    
    def __repr__(self):
        """String representation."""
        return f"BLEPeripheral('{self.name}', '{self.address}')"


class BLEAdapter:
    """BLE adapter for scanning and connecting to devices."""
    
    @staticmethod
    async def scan(duration: float = 5.0, service_uuids: Optional[List[UUID]] = None) -> List[BLEPeripheral]:
        """
        Scan for BLE devices.
        
        Args:
            duration: Scan duration in seconds
            service_uuids: Filter by service UUIDs (optional)
            
        Returns:
            List of discovered BLEPeripheral objects
        """
        # Convert UUID objects to strings for bleak
        service_filter = None
        if service_uuids:
            service_filter = [uuid.as_string() for uuid in service_uuids]
        
        # Scan for devices, keeping the advertisement data (RSSI, services)
        devices = await BleakScanner.discover(
            timeout=duration,
            service_uuids=service_filter,
            return_adv=True
        )
        
        # Create BLEPeripheral objects
        peripherals = [BLEPeripheral(device, adv) for device, adv in devices.values()]
        
        return peripherals
    
    @staticmethod
    async def connect_to_device(peripheral: BLEPeripheral) -> bool:
        """
        Connect to a BLE peripheral.
        
        Args:
            peripheral: BLEPeripheral to connect to
            
        Returns:
            True if connected successfully
        """
        return await peripheral.connect()
    
    @staticmethod
    def run_async(coro):
        """
        Run an async coroutine in a new or existing event loop.
        
        Args:
            coro: Coroutine to run
            
        Returns:
            Result of the coroutine
        """
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
        
        return loop.run_until_complete(coro)


# Convenience function for synchronous usage
def scan_devices(duration: float = 5.0, service_uuids: Optional[List[UUID]] = None) -> List[BLEPeripheral]:
    """
    Synchronous wrapper for scanning BLE devices.
    
    Args:
        duration: Scan duration in seconds
        service_uuids: Filter by service UUIDs (optional)
        
    Returns:
        List of discovered BLEPeripheral objects
    """
    return BLEAdapter.run_async(BLEAdapter.scan(duration, service_uuids))
