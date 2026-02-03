"""
Byte Pack - Binary data packing and unpacking utilities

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

MODIFIED from original BytePack.py

Changes from original:
- Python 3 compatibility (bytes vs bytearray handling)
- Simplified struct format handling
- Added type hints for clarity
- Improved float handling
- Better error messages
"""
import struct


class UnderflowException(Exception):
    """Raised when trying to read more bytes than available."""
    pass


class BytePack:
    """Helper class to pack and unpack integers and floats from a buffer."""
    
    def __init__(self, byte_buf=None):
        """
        Initialize BytePack with optional byte buffer.
        
        Args:
            byte_buf: Initial byte buffer (list or bytes)
        """
        self.i = 0
        self.bytes = list(byte_buf) if byte_buf else []
    
    def put_byte(self, v):
        """Add a single byte to the buffer."""
        self.bytes.append(v & 0xFF)
    
    def put(self, v, b=1):
        """
        Pack value into byte buffer.
        
        Args:
            v: Value to pack (int, float, or iterable of bytes)
            b: Number of bytes (for integers)
        """
        if isinstance(v, float):
            # Pack float as 4 bytes (little endian)
            packed = struct.pack("<f", v)
            for byte in packed:
                self.put_byte(byte)
        elif isinstance(v, int):
            # Pack integer as little endian
            while b:
                self.put_byte(v & 0xFF)
                v >>= 8
                b -= 1
        else:
            # Assume it's iterable (list of bytes)
            try:
                for byte in v:
                    self.put_byte(byte)
            except TypeError:
                raise ValueError(f"Cannot pack value of type {type(v)}")
    
    def get(self, b=1, t=int, signed=False):
        """
        Unpack value from byte buffer.
        
        Args:
            b: Number of bytes to read
            t: Type to return (int or float)
            signed: Whether integer is signed
            
        Returns:
            Unpacked value
            
        Raises:
            UnderflowException: If not enough bytes available
        """
        if t == int:
            if b > self.get_bytes_remaining():
                raise UnderflowException()
            r = 0
            s = 0
            top_b = 0
            while b:
                top_b = self.bytes[self.i]
                r += top_b << s
                s += 8
                self.i += 1
                b -= 1
            # Sign extend if needed
            if signed and top_b & 0x80:
                r -= 1 << s
            return r
        elif t == float:
            if 4 > self.get_bytes_remaining():
                raise UnderflowException()
            # Unpack float (little endian)
            packed = bytes(self.bytes[self.i:self.i+4])
            result = struct.unpack("<f", packed)[0]
            self.i += 4
            return result
        else:
            raise ValueError(f"Unsupported type: {t}")
    
    def get_bytes(self, max_bytes=0):
        """
        Get bytes from buffer.
        
        Args:
            max_bytes: Maximum bytes to read (0 = all remaining)
            
        Returns:
            List of bytes
        """
        if max_bytes == 0:
            rval = self.bytes[self.i:]
        else:
            rval = self.bytes[self.i:self.i+max_bytes]
        self.i += len(rval)
        return rval
    
    def get_bytes_remaining(self):
        """Return number of bytes remaining in buffer."""
        return len(self.bytes) - self.i
    
    def __len__(self):
        """Return total buffer size."""
        return len(self.bytes)
    
    def __repr__(self):
        """String representation."""
        return f"BytePack({len(self.bytes)} bytes, pos={self.i})"
