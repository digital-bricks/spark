"""room/qr.py checked against a real decoder: macOS's Core Image (CIDetector), through a small Swift script. Each text
is encoded, drawn to a PNG, decoded, and must come back exactly. Lengths cover versions 1 to 10.

    python3 room/test/qr_check.py          (macOS with swift; elsewhere it prints "skipped" and exits 0)
"""
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import qr  # noqa: E402

SWIFT = r'''
import CoreImage
import Foundation
for path in CommandLine.arguments.dropFirst() {
  let img = CIImage(contentsOf: URL(fileURLWithPath: path))!
  let d = CIDetector(ofType: CIDetectorTypeQRCode, context: nil, options: [CIDetectorAccuracy: CIDetectorAccuracyHigh])!
  let found = d.features(in: img).compactMap { ($0 as? CIQRCodeFeature)?.messageString }
  print(found.first ?? "<none>")
}
'''


def png(matrix, path, scale=8, quiet=4):
    n = (len(matrix) + 2 * quiet) * scale
    rows = []
    for y in range(n):
        my = y // scale - quiet
        row = bytearray([0])
        for x in range(n):
            mx = x // scale - quiet
            dark = 0 <= my < len(matrix) and 0 <= mx < len(matrix) and matrix[my][mx]
            row.append(0 if dark else 255)
        rows.append(bytes(row))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))  # noqa: E731
    Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 0, 0, 0, 0))
                           + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b""))


def main():
    if sys.platform != "darwin" or not shutil.which("swift"):
        print("skipped: needs macOS and swift")
        return 0
    link = "https://spark-room-relay.example.workers.dev/r/AbCdEfGhIjKlMnOpQrStUv#k=0123456789abcdefABCDEF&e=1"
    texts = ["hi", "https://example.com/", "x" * 40, "y" * 70, link, link + "&pad=" + "z" * 60, "é" * 90]
    with tempfile.TemporaryDirectory() as d:
        paths = []
        for i, t in enumerate(texts):
            m = qr.encode(t)
            p = f"{d}/{i}.png"
            png(m, p)
            paths.append((t, p, (len(m) - 17) // 4))
        (Path(d) / "read.swift").write_text(SWIFT)
        out = subprocess.run(["swift", f"{d}/read.swift", *[p for _, p, _ in paths]], capture_output=True, text=True,
                             timeout=300).stdout.splitlines()
    bad = 0
    for (t, _, ver), got in zip(paths, out + [None] * len(paths)):
        ok = got == t
        bad += not ok
        print(("ok  " if ok else "BAD ") + f"version {ver}, {len(t.encode())} bytes" + ("" if ok else f": read {got!r}"))
    print("all decoded" if not bad else f"{bad} not decoded")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
