"""
UUID Utils - Bluetooth UUID conversion and handling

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

NEW FILE - Extracted UUID utilities from original UUID.py

Changes from original:
- Simplified UUID class for Bleak compatibility
- Removed deprecated UUID conversion methods
- Added type annotations
- Cleaner string representation
"""

class UUID:
    """Helper class for working with Bluetooth UUIDs."""
    
    def __init__(self, initializer):
        """
        Initialize UUID from string, integer, or byte array.
        
        Args:
            initializer: String (hex format), integer (2-byte UUID), or bytes/list
        """
        if isinstance(initializer, str):
            # String input
            self.bytes = self._string_to_bytes(initializer)
        elif isinstance(initializer, int):
            # Integer initialized, assume a 2 byte UUID
            self.bytes = ((initializer >> 8) & 0xFF, (initializer >> 0) & 0xFF)
        else:
            # Byte array input
            self.bytes = tuple(initializer)
    
    def _string_to_bytes(self, arg):
        """Convert hex string to bytes tuple."""
        arg = arg.upper()
        arg = arg.replace("-", "")
        byte_list = [int(arg[i:i+2], 16) for i in range(0, len(arg), 2)]
        return tuple(byte_list)
    
    def _bytes_to_string(self, byte_data):
        """Convert bytes tuple to formatted hex string."""
        byte_list = ["%02X" % byte_data[i] for i in range(len(byte_data))]
        if len(byte_data) == 16:
            # Format as standard UUID with dashes
            byte_list.insert(4, '-')
            byte_list.insert(7, '-')
            byte_list.insert(10, '-')
            byte_list.insert(13, '-')
        return ''.join(byte_list)
    
    def as_string(self):
        """Return UUID as formatted hex string."""
        return self._bytes_to_string(self.bytes)
    
    def __eq__(self, other):
        """Check equality with another UUID."""
        if isinstance(other, UUID):
            return self.bytes == other.bytes
        return False
    
    def __hash__(self):
        """Return hash of UUID string."""
        return hash(self.as_string())
    
    def __str__(self):
        """String representation."""
        return self.as_string()
    
    def __repr__(self):
        """String representation."""
        return f"UUID('{self.as_string()}')"
