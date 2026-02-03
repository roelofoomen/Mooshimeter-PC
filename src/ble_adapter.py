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
        self.characteristics: Dict[str, BleakGATTCharacteristic] = {}
        self.notify_callbacks: Dict[str, Callable] = {}
    
    async def connect(self) -> bool:
        """
        Connect to the peripheral.
        
        Returns:
            True if connected successfully
        """
        try:
            # Create client with timeout parameter
            # On Windows, setting a longer timeout can help prevent premature disconnects
            self.client = BleakClient(self.device, timeout=30.0, disconnected_callback=self._on_disconnect)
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
        print(f"\n[BLE] Device {self.name} disconnected unexpectedly!")
    
    async def disconnect(self):
        """Disconnect from the peripheral."""
        if self.client and self.connected:
            await self.client.disconnect()
            self.connected = False
            print(f"Disconnected from {self.name}")
    
    async def update_rssi(self) -> int:
        """
        Update RSSI by doing a quick scan for this device.
        
        Returns:
            Current RSSI value in dBm
        """
        try:
            # Quick scan to get fresh RSSI
            scanner = BleakScanner()
            devices = await scanner.discover(timeout=0.5, return_adv=True)
            
            # Find our device by address
            for addr, (dev, adv_data) in devices.items():
                if addr.lower() == self.address.lower():
                    self.rssi = adv_data.rssi
                    return self.rssi
            
            # Device not found in scan, keep old value
            return self.rssi
        except Exception:
            # On error, return last known RSSI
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
        value = await self.client.read_gatt_char(char_uuid)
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
        await self.client.write_gatt_char(char_uuid, data, response=response)
    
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
        await self.client.start_notify(char_uuid, notification_handler)
    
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
        
        # Scan for devices
        devices = await BleakScanner.discover(
            timeout=duration,
            service_uuids=service_filter
        )
        
        # Create BLEPeripheral objects
        peripherals = []
        for device in devices:
            # Get advertisement data
            scanner = BleakScanner()
            discovered = await scanner.discover(timeout=0.5, return_adv=True)
            adv_data = discovered.get(device.address)
            
            if adv_data:
                peripheral = BLEPeripheral(device, adv_data[1])
            else:
                peripheral = BLEPeripheral(device)
            
            peripherals.append(peripheral)
        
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
