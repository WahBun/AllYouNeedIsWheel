import io
import struct
import unittest
from unittest.mock import Mock, patch

from ops import gateway_dialogs as gw


class GatewayWindowMetadataTests(unittest.TestCase):
    @staticmethod
    def reply(body=b'', *, fmt=0, kind=0, items=0):
        r = bytearray(32)
        r[0:2] = bytes([1, fmt])
        body += b'\0' * (-len(body) % 4)
        struct.pack_into('<IIII', r, 4, len(body) // 4, kind, 0, items)
        return bytes(r) + body

    def run_windows(self, windows):
        setup = bytearray(48)
        struct.pack_into('<I', setup, 32, 111)
        raw = bytes([1, 0, 11, 0, 0, 0, 12, 0]) + setup
        atom = bytearray(self.reply())
        struct.pack_into('<I', atom, 8, 123)
        raw += atom + self.reply(b''.join(struct.pack('<I', i + 1) for i in range(len(windows))))
        for visible, title, cls, pid in windows:
            attrs = bytearray(self.reply())
            attrs[26] = 2 if visible else 0
            raw += attrs
            if visible:
                raw += self.reply(title, fmt=8, kind=31, items=len(title))
            if visible and title.lower() == b'ibkr gateway':
                raw += self.reply(cls, fmt=8, kind=31, items=len(cls))
                if gw.GATEWAY_CLASS in cls.rstrip(b'\0').split(b'\0'):
                    raw += self.reply(struct.pack('<I', pid), fmt=32, kind=6, items=1)
        source = io.BytesIO(raw)
        wire = io.BytesIO()
        with patch.object(gw.select, 'select', return_value=([0], [], [])), \
                patch.object(gw.os, 'read', side_effect=lambda _, n: source.read(n)):
            counts = gw._counts(Mock(), wire, gw.time.monotonic() + 1)
        # Verify the probe never requests images, modifies windows or queries child controls.
        reqs = wire.getvalue()[12:]
        while reqs:
            op, arg, length = struct.unpack_from('<BBH', reqs)
            self.assertIn(op, {3, 15, 16, 20})
            if op == 16:
                self.assertEqual(arg, 1)
            if op == 20:
                self.assertEqual(arg, 0)
                self.assertIn(struct.unpack_from('<I', reqs, 8)[0], {39, 67, 123})
            reqs = reqs[length * 4:]
        return counts

    def test_per_process_extra_gateway_windows_and_unrelated_windows(self):
        title = b'IBKR Gateway'
        cls = (gw.GATEWAY_CLASS + b'\0') * 2
        self.assertEqual(self.run_windows([
            (True, title, cls, 22), (True, title, cls, 44),
            (True, title, cls, 22), (True, title, cls, 44),
            (False, title, cls, 44), (True, title, b'unrelated', 44),
            (True, b'Something else', cls, 44),
        ]), {'22': 2, '44': 2})
