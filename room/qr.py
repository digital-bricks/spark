"""A QR code for a link, in the terminal: Python's standard library only (room/try.sh).

Byte mode, error correction M, versions 1-10 (up to 213 bytes: a learner's link is ~120). The method follows Project
Nayuki's QR Code generator (MIT licence, https://www.nayuki.io/page/qr-code-generator-library), rewritten here: the
function patterns, Reed-Solomon over GF(256), interleaving, the zigzag placement and the eight masks with their
penalty. Checked against macOS's own decoder (room/test/qr_check.py).

    python3 room/qr.py "https://…"      prints it, black on white, two rows of modules per line
"""
import sys

# error correction M, versions 0 (unused) to 10: codewords per block, blocks
ECC_PER_BLOCK = (-1, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26)
BLOCKS = (-1, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5)
FORMAT_M = 0  # the format bits' code for level M


def _raw_modules(ver):
    n = (16 * ver + 128) * ver + 64
    if ver >= 2:
        k = ver // 7 + 2
        n -= (25 * k - 10) * k - 55
        if ver >= 7:
            n -= 36
    return n


def _data_codewords(ver):
    return _raw_modules(ver) // 8 - ECC_PER_BLOCK[ver] * BLOCKS[ver]


def _gf_mul(x, y):
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree):
    out = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            out[j] = _gf_mul(out[j], root)
            if j + 1 < degree:
                out[j] ^= out[j + 1]
        root = _gf_mul(root, 0x02)
    return out


def _rs_remainder(data, divisor):
    out = [0] * len(divisor)
    for b in data:
        factor = b ^ out.pop(0)
        out.append(0)
        for i, coef in enumerate(divisor):
            out[i] ^= _gf_mul(coef, factor)
    return out


def _alignment(ver, size):
    if ver == 1:
        return []
    k = ver // 7 + 2
    step = (ver * 4 + k * 2 + 1) // (k * 2 - 2) * 2
    return [6] + sorted(size - 7 - i * step for i in range(k - 1))


def _mask(m, x, y):
    return (
        (x + y) % 2 == 0, y % 2 == 0, x % 3 == 0, (x + y) % 3 == 0,
        (x // 3 + y // 2) % 2 == 0, x * y % 2 + x * y % 3 == 0,
        (x * y % 2 + x * y % 3) % 2 == 0, ((x + y) % 2 + x * y % 3) % 2 == 0,
    )[m]


def _penalty(mod):
    size, p = len(mod), 0
    lines = [row for row in mod] + [[mod[y][x] for y in range(size)] for x in range(size)]
    for line in lines:
        run, prev = 0, None
        for v in line:
            run = run + 1 if v == prev else 1
            prev = v
            if run == 5:
                p += 3
            elif run > 5:
                p += 1
        padded = [False] * 4 + list(line) + [False] * 4
        for i in range(len(padded) - 10):
            w = padded[i:i + 11]
            if w == [True, False, True, True, True, False, True, False, False, False, False] or \
               w == [False, False, False, False, True, False, True, True, True, False, True]:
                p += 40
    for y in range(size - 1):
        for x in range(size - 1):
            if mod[y][x] == mod[y][x + 1] == mod[y + 1][x] == mod[y + 1][x + 1]:
                p += 3
    total, dark = size * size, sum(map(sum, mod))
    p += ((abs(dark * 20 - total * 10) + total - 1) // total - 1) * 10
    return p


def encode(text):
    """The matrix (rows of booleans, True dark) for text, as bytes in UTF-8."""
    data = text.encode("utf-8")
    for ver in range(1, 11):
        count_bits = 8 if ver < 10 else 16
        if 4 + count_bits + 8 * len(data) <= _data_codewords(ver) * 8:
            break
    else:
        raise ValueError(f"too long for a QR code here: {len(data)} bytes (at most 213)")
    cap = _data_codewords(ver) * 8
    bits = [0, 1, 0, 0] + [(len(data) >> i) & 1 for i in reversed(range(count_bits))]
    for b in data:
        bits += [(b >> i) & 1 for i in reversed(range(8))]
    bits += [0] * min(4, cap - len(bits))
    bits += [0] * (-len(bits) % 8)
    words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(words) < cap // 8:
        words.append(pad)
        pad ^= 0xEC ^ 0x11

    # error correction, blocks interleaved
    nblocks, ecc_len, raw = BLOCKS[ver], ECC_PER_BLOCK[ver], _raw_modules(ver) // 8
    short_n, short_len = nblocks - raw % nblocks, raw // nblocks
    div, blocks, k = _rs_divisor(ecc_len), [], 0
    for i in range(nblocks):
        dat = words[k:k + short_len - ecc_len + (0 if i < short_n else 1)]
        k += len(dat)
        ecc = _rs_remainder(dat, div)
        if i < short_n:
            dat = dat + [0]
        blocks.append(dat + ecc)
    stream = [blk[i] for i in range(len(blocks[0])) for j, blk in enumerate(blocks)
              if i != short_len - ecc_len or j >= short_n]

    size = ver * 4 + 17
    mod = [[False] * size for _ in range(size)]
    fn = [[False] * size for _ in range(size)]

    def put(x, y, dark):
        mod[y][x] = dark
        fn[y][x] = True

    for i in range(size):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < size and 0 <= y < size:
                    put(x, y, max(abs(dx), abs(dy)) not in (2, 4))
    al = _alignment(ver, size)
    for i, ax in enumerate(al):
        for j, ay in enumerate(al):
            if (i == 0 and j == 0) or (i == 0 and j == len(al) - 1) or (i == len(al) - 1 and j == 0):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    put(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)

    def format_bits(mask):
        d = FORMAT_M << 3 | mask
        rem = d
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        b = (d << 10 | rem) ^ 0x5412
        bit = lambda i: (b >> i) & 1 == 1  # noqa: E731
        for i in range(6):
            put(8, i, bit(i))
        put(8, 7, bit(6))
        put(8, 8, bit(7))
        put(7, 8, bit(8))
        for i in range(9, 15):
            put(14 - i, 8, bit(i))
        for i in range(8):
            put(size - 1 - i, 8, bit(i))
        for i in range(8, 15):
            put(8, size - 15 + i, bit(i))
        put(8, size - 8, True)

    format_bits(0)  # reserves the format areas before the data goes in
    if ver >= 7:
        rem = ver
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        vb = ver << 12 | rem
        for i in range(18):
            dark = (vb >> i) & 1 == 1
            a, b = size - 11 + i % 3, i // 3
            put(a, b, dark)
            put(b, a, dark)

    i, right = 0, size - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                y = size - 1 - vert if ((right + 1) & 2) == 0 else vert
                if not fn[y][x] and i < len(stream) * 8:
                    mod[y][x] = (stream[i >> 3] >> (7 - (i & 7))) & 1 == 1
                    i += 1
        right -= 2

    def masked(m):
        out = [row[:] for row in mod]
        for y in range(size):
            for x in range(size):
                if not fn[y][x] and _mask(m, x, y):
                    out[y][x] = not out[y][x]
        return out

    best = None
    for m in range(8):
        format_bits(m)  # the format bits are part of what the penalty sees
        cand = masked(m)
        p = _penalty(cand)
        if best is None or p < best[0]:
            best = (p, m)
    format_bits(best[1])
    return masked(best[1])


def terminal(matrix, quiet=4):
    """The matrix as text: black on white whatever the terminal's colours, two rows of modules per line."""
    size = len(matrix) + 2 * quiet
    at = lambda x, y: 0 <= y - quiet < len(matrix) and 0 <= x - quiet < len(matrix) and matrix[y - quiet][x - quiet]  # noqa: E731
    out = []
    for y in range(0, size, 2):
        line = ""
        for x in range(size):
            top, bottom = at(x, y), y + 1 < size and at(x, y + 1)
            line += "█" if top and bottom else "▀" if top else "▄" if bottom else " "
        out.append("\x1b[30;47m" + line + "\x1b[0m")
    return "\n".join(out)


if __name__ == "__main__":
    print(terminal(encode(sys.argv[1])))
