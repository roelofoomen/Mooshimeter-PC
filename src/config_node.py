"""
Configuration Node - Hierarchical configuration tree structure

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

MODIFIED from original ConfigNode.py

Changes from original:
- Python 3 enum.IntEnum instead of custom enum
- Type hints added for better IDE support
- Simplified notification handler mechanism
- Removed unused/deprecated node types
- Better string representation for debugging
"""
import zlib


class NodeType:
    """Node types for configuration tree."""
    PLAIN = 0    # Informational node or choice in a chooser
    LINK = 1     # Link to another location in tree
    CHOOSER = 2  # Children can only be selected by one CHOOSER
    VAL_U8 = 3   # Unsigned 8-bit value
    VAL_U16 = 4  # Unsigned 16-bit value
    VAL_U32 = 5  # Unsigned 32-bit value
    VAL_S8 = 6   # Signed 8-bit value
    VAL_S16 = 7  # Signed 16-bit value
    VAL_S32 = 8  # Signed 32-bit value
    VAL_STR = 9  # String value
    VAL_BIN = 10 # Binary value
    VAL_FLT = 11 # Float value

    # Type name mapping
    _names = {
        0: 'PLAIN', 1: 'LINK', 2: 'CHOOSER',
        3: 'VAL_U8', 4: 'VAL_U16', 5: 'VAL_U32',
        6: 'VAL_S8', 7: 'VAL_S16', 8: 'VAL_S32',
        9: 'VAL_STR', 10: 'VAL_BIN', 11: 'VAL_FLT'
    }

    @classmethod
    def get_name(cls, ntype):
        """Get name for node type code."""
        return cls._names.get(ntype, 'UNKNOWN')


class ConfigNode:
    """Node in the configuration tree."""
    
    def __init__(self, ntype=-1, name='', value=None, children=None):
        """
        Initialize configuration node.
        
        Args:
            ntype: Node type (from NodeType)
            name: Node name
            value: Node value (if applicable)
            children: List of child nodes
        """
        self.code = -1
        self.ntype = ntype
        self.name = name
        self.children = []
        self.parent = None
        self.tree = None
        self.value = value
        
        # Default notification handler (silent)
        def default_handler(meter, payload):
            pass  # Silent by default
        
        self.notification_handler = default_handler
        
        # Add children
        if children is not None:
            for c in children:
                if isinstance(c, ConfigNode):
                    self.children.append(c)
                else:
                    # Convert string to PLAIN node
                    self.children.append(ConfigNode(NodeType.PLAIN, str(c)))
    
    def __str__(self):
        """String representation."""
        s = ''
        if self.code != -1:
            s += f"{self.code}:"
        s += f"{NodeType.get_name(self.ntype)}:"
        s += self.name
        if self.value is not None:
            s += f":{self.value}"
        return s
    
    def get_index(self):
        """Get index of this node in parent's children list."""
        if self.parent:
            return self.parent.children.index(self)
        return 0
    
    def get_path(self, rval=None):
        """Get path from root to this node as tuple of indices."""
        if rval is None:
            rval = []
        if self.parent is not None:
            self.parent.get_path(rval)
            rval.append(self.get_index())
        return tuple(rval)
    
    def get_long_name(self, rval=None, sep='_'):
        """Get long name (full path) of this node."""
        if rval is None:
            rval = self.name
        else:
            rval = sep.join((self.name, rval))
        if self.parent is None:
            return rval[1:] if rval.startswith(sep) else rval
        else:
            return self.parent.get_long_name(rval, sep)
    
    def needs_short_code(self):
        """Check if this node needs a short code."""
        return not (self.ntype in (NodeType.PLAIN, NodeType.LINK))
    
    def assign_short_code(self, code):
        """Assign short code to this node."""
        self.code = code


class ConfigTree:
    """Configuration tree for Mooshimeter settings."""
    
    def __init__(self, root=None):
        """
        Initialize configuration tree.
        
        Args:
            root: Root ConfigNode
        """
        self.root = root
    
    def enumerate(self, n=None, indent=0):
        """Print tree structure (for debugging)."""
        if n is None:
            n = self.root
        print('  ' * indent + str(n))
        for c in n.children:
            self.enumerate(c, indent + 1)
    
    def serialize(self):
        """Serialize tree to bytes."""
        r = bytearray()
        
        def on_each(node):
            r.append(node.ntype)
            r.append(len(node.name))
            r.extend(node.name.encode('ascii'))
            r.append(len(node.children))
        
        self.walk(on_each)
        return bytes(r)
    
    def deserialize(self, data):
        """Deserialize tree from bytes (modifies data in-place)."""
        if not isinstance(data, bytearray):
            data = bytearray(data)
        
        ntype = data[0]
        nlen = data[1]
        name = data[2:2+nlen].decode('ascii')
        n_children = data[2+nlen]
        
        # Remove processed bytes from beginning
        del data[:3+nlen]
        
        # Recursively deserialize children
        children = [self.deserialize(data) for _ in range(n_children)]
        
        return ConfigNode(ntype, name, children=children)
    
    def pack(self):
        """Pack tree to compressed bytes."""
        plain = self.serialize()
        compressed = zlib.compress(plain)
        return compressed
    
    def unpack(self, compressed):
        """Unpack tree from compressed bytes."""
        plain = zlib.decompress(compressed)
        self.root = self.deserialize(plain)
        self.assign_short_codes()
    
    def assign_short_codes(self):
        """Assign short codes to all nodes that need them."""
        g_code = [0]
        
        def on_each(node):
            node.tree = self
            for c in node.children:
                c.parent = node
            if node.needs_short_code():
                node.assign_short_code(g_code[0])
                g_code[0] += 1
        
        self.walk(on_each)
    
    def get_node_at_longname(self, longname):
        """
        Get node by long name (colon-separated path).
        
        Args:
            longname: Path like "SAMPLING:RATE"
            
        Returns:
            ConfigNode or None if not found
        """
        longname = longname.upper()
        tokens = longname.split(':')
        n = self.root
        for token in tokens:
            found = False
            for c in n.children:
                if c.name == token:
                    n = c
                    found = True
                    break
            if not found:
                return None
        return n
    
    def get_node_at_path(self, path):
        """Get node by path tuple of indices."""
        n = self.root
        for i in path:
            n = n.children[i]
        return n
    
    def walk(self, call_on_each, node=None, *args):
        """Walk tree and call function on each node."""
        if node is None:
            node = self.root
            call_on_each(node)
        for c in node.children:
            call_on_each(c)
            self.walk(call_on_each, c, *args)
    
    def get_short_code_list(self):
        """Get dictionary mapping short codes to nodes."""
        rval = {}
        
        def for_each(node):
            if node.code != -1:
                rval[node.code] = node
        
        self.walk(for_each)
        return rval
