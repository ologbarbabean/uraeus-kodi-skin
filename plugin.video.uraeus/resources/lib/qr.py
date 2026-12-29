"""Tiny pure-Python QR code writer (byte mode, error correction M, versions 1-10) with a PNG
writer on zlib. No Kodi or third-party imports, so it runs on Android, LibreELEC and desktop.

    qr.png_file("https://auth.trakt.tv/activate", "special path or OS path", box=8)

Encodes up to 213 bytes (version 10-M), plenty for sign-in and sign-up links.
Written for Uraeus from the QR spec (ISO/IEC 18004); always uses mask 0, which scanners
accept (the mask only affects how easy a code is to read, and 0 reads fine on screens).
"""
import struct
import zlib

# version: (ec codewords per block, [(blocks, data codewords per block), ...]) for level M
_EC_M = {
    1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]),
    5: (24, [(2, 43)]), 6: (16, [(4, 27)]), 7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]),
    9: (22, [(3, 36), (2, 37)]), 10: (26, [(4, 43), (1, 44)]),
}
_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34],
          7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50]}

# GF(256) with polynomial 0x11d
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gf_mul(a, b):
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _rs_generator(n):
    g = [1]
    for i in range(n):
        ng = [0] * (len(g) + 1)
        for j, c in enumerate(g):
            ng[j] ^= c
            ng[j + 1] ^= _gf_mul(c, _EXP[i])
        g = ng
    return g


def rs_ecc(data, n):
    """Reed-Solomon error correction codewords (n of them) for data."""
    gen = _rs_generator(n)
    rem = list(data) + [0] * n
    for i in range(len(data)):
        coef = rem[i]
        if coef:
            for j in range(1, len(gen)):
                rem[i + j] ^= _gf_mul(gen[j], coef)
    return rem[len(data):]


def _pick_version(nbytes):
    for v in range(1, 11):
        ec, groups = _EC_M[v]
        cap = sum(b * d for b, d in groups)
        count_bits = 8 if v < 10 else 16
        if 4 + count_bits + 8 * nbytes <= cap * 8:
            return v
    raise ValueError("text too long for a QR code here (max 213 bytes)")


def _codewords(data, v):
    ec, groups = _EC_M[v]
    cap = sum(b * d for b, d in groups)
    bits = [0, 1, 0, 0]  # byte mode
    count_bits = 8 if v < 10 else 16
    bits += [(len(data) >> i) & 1 for i in range(count_bits - 1, -1, -1)]
    for byte in data:
        bits += [(byte >> i) & 1 for i in range(7, -1, -1)]
    bits += [0] * min(4, cap * 8 - len(bits))  # terminator
    bits += [0] * (-len(bits) % 8)
    words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0
    while len(words) < cap:
        words.append(0xEC if pad % 2 == 0 else 0x11)
        pad += 1
    blocks, k = [], 0
    for count, size in groups:
        for _ in range(count):
            blocks.append(words[k:k + size])
            k += size
    eccs = [rs_ecc(b, ec) for b in blocks]
    out = []
    for i in range(max(len(b) for b in blocks)):
        out += [b[i] for b in blocks if i < len(b)]
    for i in range(ec):
        out += [e[i] for e in eccs]
    return out


def _bch(value, poly, poly_bits):
    v = value << (poly_bits - 1)
    while v.bit_length() >= poly_bits:
        v ^= poly << (v.bit_length() - poly_bits)
    return v


def matrix(text):
    """QR modules as a list of rows of 0/1 (no quiet zone)."""
    data = text.encode("utf-8")
    v = _pick_version(len(data))
    n = 17 + 4 * v
    m = [[None] * n for _ in range(n)]

    def put(r, c, val):
        m[r][c] = 1 if val else 0

    # finder patterns + separators
    for (fr, fc) in ((0, 0), (0, n - 7), (n - 7, 0)):
        for r in range(-1, 8):
            for c in range(-1, 8):
                rr, cc = fr + r, fc + c
                if 0 <= rr < n and 0 <= cc < n:
                    on = (0 <= r <= 6 and 0 <= c <= 6 and
                          (r in (0, 6) or c in (0, 6) or (2 <= r <= 4 and 2 <= c <= 4)))
                    put(rr, cc, on)
    # timing patterns
    for i in range(8, n - 8):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    # alignment patterns
    pos = _ALIGN[v]
    for r in pos:
        for c in pos:
            if m[r][c] is not None:  # overlaps a finder
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    put(r + dr, c + dc, max(abs(dr), abs(dc)) != 1)
    # dark module
    put(n - 8, 8, 1)
    # reserve format areas
    for i in range(9):
        if m[8][i] is None:
            m[8][i] = 0
        if m[i][8] is None:
            m[i][8] = 0
    for i in range(8):
        if m[8][n - 1 - i] is None:
            m[8][n - 1 - i] = 0
        if m[n - 1 - i][8] is None:
            m[n - 1 - i][8] = 0
    # version info (v7+)
    if v >= 7:
        vinfo = (v << 12) | _bch(v, 0x1F25, 13)
        for i in range(18):
            bit = (vinfo >> i) & 1
            put(n - 11 + i % 3, i // 3, bit)
            put(i // 3, n - 11 + i % 3, bit)
    reserved = [[cell is not None for cell in row] for row in m]

    # data, zigzag from the bottom right, mask 0: (r + c) % 2 == 0 flips
    bits = []
    for w in _codewords(data, v):
        bits += [(w >> i) & 1 for i in range(7, -1, -1)]
    k = 0
    upward = True
    col = n - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(n - 1, -1, -1) if upward else range(n)
        for r in rows:
            for c in (col, col - 1):
                if not reserved[r][c]:
                    b = bits[k] if k < len(bits) else 0
                    k += 1
                    m[r][c] = b ^ ((r + c) % 2 == 0)
        upward = not upward
        col -= 2

    # format info: level M (00), mask 0
    fmt = (0b00 << 3) | 0
    fbits = ((fmt << 10) | _bch(fmt, 0x537, 11)) ^ 0x5412
    for i in range(15):
        bit = (fbits >> i) & 1
        # first copy, around the top-left finder
        if i < 6:
            put(i, 8, bit)
        elif i == 6:
            put(7, 8, bit)
        elif i == 7:
            put(8, 8, bit)
        elif i == 8:
            put(8, 7, bit)
        else:
            put(8, 14 - i, bit)
        # second copy: top-right row, then bottom-left column
        if i < 8:
            put(8, n - 1 - i, bit)
        else:
            put(n - 15 + i, 8, bit)
    return [[1 if cell else 0 for cell in row] for row in m]


def png_bytes(text, box=8, border=4, dark=(10, 9, 7), light=(245, 239, 227)):
    mods = matrix(text)
    size = (len(mods) + 2 * border) * box
    rows = []
    quiet = bytes(light) * size
    for _ in range(border * box):
        rows.append(quiet)
    for row in mods:
        line = bytes(light) * (border * box)
        for cell in row:
            line += bytes(dark if cell else light) * box
        line += bytes(light) * (border * box)
        rows += [line] * box
    for _ in range(border * box):
        rows.append(quiet)
    raw = b"".join(b"\x00" + r for r in rows)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def png_file(text, path, **kw):
    with open(path, "wb") as f:
        f.write(png_bytes(text, **kw))
    return path
