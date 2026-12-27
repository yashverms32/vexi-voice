"""Make opaque PNG icons using only the standard library."""
import struct
import zlib
from pathlib import Path


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def icon(size):
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            u, v = x / size, y / size
            # A simple V formed by two rounded diagonal strokes.
            distance = min(abs(u - (0.27 + (v - 0.27) * 0.5)),
                           abs(u - (0.73 - (v - 0.27) * 0.5)))
            alpha = min(1, max(0, (0.045 - distance) * size)) if 0.27 < v < 0.73 else 0
            rows.extend(round(a + (b - a) * alpha) for a, b in zip((36, 92, 84), (240, 247, 240)))
    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


if __name__ == "__main__":
    for size in (180, 192, 512):
        (Path(__file__).parent / "web" / f"icon-{size}.png").write_bytes(icon(size))
