"""Offline tests for reading keys from the terminal (main.py check_keyboard)."""
import sys
import unittest
from unittest import mock

import main


class EscapeSequenceTests(unittest.TestCase):
    def keys(self, *chunks):
        """Keys check_keyboard returns while the terminal delivers chunks,
        each a separate read of at most 64 bytes."""
        with mock.patch.object(main.MooshimeterTerminal, '_setup_keyboard',
                               lambda t: setattr(t, 'keyboard_method', 'termios')):
            t = main.MooshimeterTerminal()
        chunks = [c.encode() for c in chunks]
        with mock.patch('select.select', lambda r, w, x, timeout: (r if chunks else [], [], [])), \
                mock.patch('os.read', lambda fd, n: chunks.pop(0)), \
                mock.patch.object(sys, 'stdin', mock.Mock(fileno=lambda: 0)):
            keys = []
            while chunks or t.pending_keys:
                key = t.check_keyboard()
                if key:
                    keys.append(key)
        return keys

    def test_arrow_keys_are_dropped(self):
        self.assertEqual(self.keys('r\x1b[Dd\x1bOA'), ['r', 'd'])

    def test_arrow_key_split_across_reads(self):
        # A held arrow key: 21 whole ESC [ D sequences plus the ESC of the
        # next fill one 64-byte read, its '[D' comes in the next. The D must
        # not be read as depth up.
        self.assertEqual(self.keys('\x1b[D' * 21 + '\x1b', '[Dr'), ['r'])
        self.assertEqual(self.keys('\x1b[D' * 21 + '\x1b[', 'Dr'), ['r'])

    def test_lone_escape_key_is_dropped(self):
        self.assertEqual(self.keys('\x1b'), [])


if __name__ == '__main__':
    unittest.main()
