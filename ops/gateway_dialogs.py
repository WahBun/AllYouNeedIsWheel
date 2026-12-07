"""Count visible native Gateway windows by JVM. Read only X11 window metadata."""
from collections import Counter
import os
import select
import struct
import subprocess
import time

GATEWAY_CLASS = b'ibcalpha-ibc-IbcGateway'


def _counts(reader, writer, deadline):
    def read(n):
        data = bytearray()
        while len(data) < n:
            if not select.select([reader], [], [], max(0, deadline - time.monotonic()))[0]:
                raise TimeoutError
            part = os.read(reader.fileno(), n - len(data))
            if not part:
                raise EOFError
            data.extend(part)
        return data

    def request(op, data, arg=0):
        writer.write(struct.pack('<BBH', op, arg, 1 + len(data) // 4) + data)
        writer.flush()
        reply = read(32)
        size = struct.unpack_from('<I', reply, 4)[0] * 4
        if reply[0] != 1 or size > 65536:
            raise ValueError('Unexpected X11 reply')
        return reply + read(size)

    def prop(wid, atom, expected_type, bits):
        # GetProperty, delete=False. Only request the three allowlisted properties.
        reply = request(20, struct.pack('<5I', wid, atom, expected_type, 0, 32))
        kind, remaining, items = struct.unpack_from('<3I', reply, 8)
        if kind == expected_type and reply[1] == bits and not remaining:
            return bytes(reply[32:32 + items * (bits // 8)])
        return b''

    writer.write(struct.pack('<BBHHHHH', ord('l'), 0, 11, 0, 0, 0, 0))
    writer.flush()
    header = read(8)
    if header[0] != 1:
        raise ValueError('X11 unavailable')
    setup = read(struct.unpack_from('<H', header, 6)[0] * 4)
    vendor = struct.unpack_from('<H', setup, 16)[0]
    root = struct.unpack_from('<I', setup, 32 + (vendor + 3) // 4 * 4 + setup[21] * 8)[0]
    name = b'_NET_WM_PID'
    pid_atom = struct.unpack_from('<I', request(16, struct.pack('<H2x', len(name))
                                                + name + b'\0', arg=1), 8)[0]
    if not pid_atom:
        raise ValueError('No window owner metadata')
    tree = request(15, struct.pack('<I', root))
    counts = Counter()
    for (wid,) in struct.iter_unpack('<I', tree[32:]):
        if request(3, struct.pack('<I', wid))[26] != 2:  # IsViewable
            continue
        if prop(wid, 39, 31, 8).lower() != b'ibkr gateway':
            continue
        if GATEWAY_CLASS not in prop(wid, 67, 31, 8).rstrip(b'\0').split(b'\0'):
            continue
        owner = prop(wid, pid_atom, 6, 32)
        if len(owner) != 4:
            raise ValueError('Gateway window owner unavailable')
        counts[str(struct.unpack('<I', owner)[0])] += 1
    return counts


def window_counts(docker, cid):
    """None means observation unavailable. Never read pixels or dialog contents."""
    try:
        with subprocess.Popen([docker, 'exec', '-i', cid, 'socat', 'STDIO',
                               'UNIX-CONNECT:/tmp/.X11-unix/X1'], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            try:
                return _counts(proc.stdout, proc.stdin, time.monotonic() + 4)
            finally:
                proc.kill()
    except (OSError, EOFError, struct.error, IndexError, ValueError):
        return None
