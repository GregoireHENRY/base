"""base's app icons (the site installed as an app on a phone: Chrome's "Install app"): a bold "b" on a dark square,
drawn with 4x4 samples per pixel and written as PNG with the standard library alone. Run from the repository's root:
`uv run python deploy/icons.py`; the icons go to src/base/web/icons, where manifest.webmanifest names them."""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "src" / "base" / "web" / "icons"
BG = (0x16, 0x17, 0x1A)  # near the site's dark top bar, a shade lighter to show on a dark home screen
INK = (0xE6, 0xE6, 0xE8)  # the site's dark-theme ink
SAMPLES = 4


def in_b(u: float, v: float, scale: float) -> bool:
    """The "b", in a unit square, scaled about its centre: a stem and a round bowl at its foot."""
    u, v = 0.5 + (u - 0.5) / scale, 0.5 + (v - 0.5) / scale
    if 0.3375 <= u <= 0.4125 and 0.25 <= v <= 0.75:
        return True
    return 0.075 <= math.hypot(u - 0.5125, v - 0.6) <= 0.15


def in_square(u: float, v: float, radius: float) -> bool:
    """The background: a square with rounded corners (radius 0: the whole square)."""
    if radius <= 0:
        return True
    cu, cv = min(max(u, radius), 1 - radius), min(max(v, radius), 1 - radius)
    return (u - cu) ** 2 + (v - cv) ** 2 <= radius * radius


def draw(n: int, radius: float, scale: float) -> bytes:
    rows = []
    for j in range(n):
        row = bytearray(b"\x00")  # PNG filter: none
        for i in range(n):
            back = ink = 0
            for a in range(SAMPLES):
                for b in range(SAMPLES):
                    u, v = (i + (a + 0.5) / SAMPLES) / n, (j + (b + 0.5) / SAMPLES) / n
                    if in_square(u, v, radius):
                        if in_b(u, v, scale):
                            ink += 1
                        else:
                            back += 1
            covered = back + ink
            if not covered:
                row += b"\x00\x00\x00\x00"
                continue
            row += bytes(round((INK[k] * ink + BG[k] * back) / covered) for k in range(3))
            row.append(round(255 * covered / SAMPLES**2))
        rows.append(bytes(row))
    return b"".join(rows)


def png(path: Path, n: int, pixels: bytes) -> None:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", n, n, 8, 6, 0, 0, 0)  # 8 bits per channel, RGBA
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(pixels, 9))
                     + chunk(b"IEND", b""))


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    # "any": rounded corners, the "b" large. "maskable": the whole square, the "b" inside the circle Android keeps
    # whatever shape the home screen cuts (the middle 80%).
    for name, n, radius, scale in (("base-192.png", 192, 0.2, 1.0), ("base-512.png", 512, 0.2, 1.0),
                                   ("base-maskable-512.png", 512, 0.0, 0.8)):
        png(OUT / name, n, draw(n, radius, scale))
        print(OUT / name)


if __name__ == "__main__":
    main()
