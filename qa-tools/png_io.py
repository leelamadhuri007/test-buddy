"""Minimal PNG reader/writer (standard library only): 8-bit grey, grey+alpha, RGB, RGBA and palette images,
not interlaced - what device screenshots use. Pixels are returned as grey levels (0-255), one bytearray per image."""
import struct
import zlib

_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_PIXELS = 50_000_000      # larger images are refused before they are unpacked (a 4K screen has 8 million)


class PngError(Exception):
    pass


def _chunks(data):
    if data[:8] != SIGNATURE:
        raise PngError("not a PNG file")
    pos = 8
    while pos < len(data):
        if pos + 8 > len(data):
            raise PngError("damaged or incomplete PNG")
        n, kind = struct.unpack(">I4s", data[pos:pos + 8])
        yield kind, data[pos + 8:pos + 8 + n]
        pos += 12 + n


def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def check(data):
    """PngError unless these bytes are a complete, undamaged PNG of any kind (also one read_grey does not support)."""
    kinds, pos = [], 8
    for kind, body in _chunks(data):
        pos += 12 + len(body)
        if data[pos - 4:pos] != struct.pack(">I", zlib.crc32(kind + body) & 0xffffffff):
            raise PngError("damaged or incomplete PNG")
        kinds.append(kind)
        if kind == b"IEND":
            break
    if not kinds or kinds[0] != b"IHDR" or b"IDAT" not in kinds or kinds[-1] != b"IEND":
        raise PngError("damaged or incomplete PNG")


def _unpack(data):
    """-> (width, height, colour type, palette, unpacked rows). Any problem with the file is a PngError."""
    try:
        return _unpack_chunks(data)
    except (struct.error, zlib.error):
        raise PngError("damaged PNG") from None


def _unpack_chunks(data):
    idat, palette, w = [], None, None
    for kind, body in _chunks(data):
        if kind == b"IHDR":
            w, h, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", body)
            if depth != 8 or interlace or ctype not in _CHANNELS:
                raise PngError(f"unsupported PNG (bit depth {depth}, colour type {ctype}, interlace {interlace})")
        elif kind == b"PLTE":
            palette = body
        elif kind == b"IDAT":
            idat.append(body)
        elif kind == b"IEND":
            break
    if w is None:
        raise PngError("no IHDR")
    if not w or not h:
        raise PngError("damaged PNG")
    if w * h > MAX_PIXELS:
        raise PngError("too large")
    size = h * (1 + w * _CHANNELS[ctype])
    raw = zlib.decompressobj().decompress(b"".join(idat), size)      # never unpacks more than the image needs
    if len(raw) < size or (ctype == 3 and not palette):
        raise PngError("damaged or incomplete PNG")
    return w, h, ctype, palette, raw


def read_grey(path):
    """-> (width, height, grey bytearray of width*height). PngError: not a PNG, or one that cannot be read."""
    with open(path, "rb") as f:
        w, h, ctype, palette, raw = _unpack(f.read())
    try:
        return w, h, _grey(w, h, ctype, palette, raw)
    except IndexError:                                                # a pixel outside the palette
        raise PngError("damaged PNG") from None


def _grey(w, h, ctype, palette, raw):
    ch = _CHANNELS[ctype]
    stride = w * ch
    prev = bytearray(stride)
    grey = bytearray(w * h)
    pos = 0
    for y in range(h):
        ftype = raw[pos]
        line = bytearray(raw[pos + 1:pos + 1 + stride])
        pos += 1 + stride
        if ftype == 1:
            for i in range(ch, stride):
                line[i] = (line[i] + line[i - ch]) & 255
        elif ftype == 2:
            line = bytearray((x + p) & 255 for x, p in zip(line, prev))
        elif ftype == 3:
            for i in range(stride):
                left = line[i - ch] if i >= ch else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 255
        elif ftype == 4:
            for i in range(stride):
                left = line[i - ch] if i >= ch else 0
                up_left = prev[i - ch] if i >= ch else 0
                line[i] = (line[i] + _paeth(left, prev[i], up_left)) & 255
        elif ftype != 0:
            raise PngError(f"bad filter {ftype}")
        prev = line
        row = y * w
        if ctype == 0 or ctype == 4:
            grey[row:row + w] = line[0::ch]
        elif ctype == 3:
            grey[row:row + w] = bytes((palette[3 * i] * 3 + palette[3 * i + 1] * 6 + palette[3 * i + 2]) // 10
                                      for i in line)
        else:
            r, g, b = line[0::ch], line[1::ch], line[2::ch]
            grey[row:row + w] = bytes((x * 3 + y2 * 6 + z) // 10 for x, y2, z in zip(r, g, b))
    return grey


def write_rgb(path, w, h, rows, filters=(0,)):
    """rows: list of h bytes objects of w*3 RGB. filters: filter types used in turn (for testing the reader)."""
    out, prev = bytearray(), bytes(w * 3)
    for y, row in enumerate(rows):
        f = filters[y % len(filters)]
        enc = bytearray(row)
        if f == 1:
            enc = bytearray((row[i] - (row[i - 3] if i >= 3 else 0)) & 255 for i in range(len(row)))
        elif f == 2:
            enc = bytearray((row[i] - prev[i]) & 255 for i in range(len(row)))
        elif f == 3:
            enc = bytearray((row[i] - (((row[i - 3] if i >= 3 else 0) + prev[i]) >> 1)) & 255 for i in range(len(row)))
        elif f == 4:
            enc = bytearray((row[i] - _paeth(row[i - 3] if i >= 3 else 0, prev[i], prev[i - 3] if i >= 3 else 0)) & 255
                            for i in range(len(row)))
        out.append(f)
        out += enc
        prev = row

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xffffffff)

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(bytes(out), 6)) + chunk(b"IEND", b""))
