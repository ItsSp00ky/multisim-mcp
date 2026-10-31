"""Read and write the .ms14 container: 900k XML blocks compressed with PKWARE DCL implode.

Layout: ASCII signature, then a (total size, 0) uint32 pair, then blocks of
(uncompressed size, compressed size, data). The explode side follows zlib's contrib/blast.
"""

import struct
from pathlib import Path

MAGIC = b"MSMCompressedElectronicsWorkbenchXML"
PLAIN_MARKER = b"<MSMElectronicsWorkbench"
BLOCK_SIZE = 900_000
DICT_BITS = 6
MAX_DIST = 1 << (DICT_BITS + 6)
MAX_LEN = 518
END_CODE = 519
MAX_TOTAL = 500_000_000

LITLEN = bytes([11, 124, 8, 7, 28, 7, 188, 13, 76, 4, 10, 8, 12, 10, 12, 10, 8, 23, 8, 9, 7, 6, 7, 8, 7, 6, 55, 8, 23, 24, 12, 11, 7, 9, 11, 12, 6, 7, 22, 5, 7, 24, 6, 11, 9, 6, 7, 22, 7, 11, 38, 7, 9, 8, 25, 11, 8, 11, 9, 12, 8, 12, 5, 38, 5, 38, 5, 11, 7, 5, 6, 21, 6, 10, 53, 8, 7, 24, 10, 27, 44, 253, 253, 253, 252, 252, 252, 13, 12, 45, 12, 45, 12, 61, 12, 45, 44, 173])
LENLEN = bytes([2, 35, 36, 53, 38, 23])
DISTLEN = bytes([2, 20, 53, 230, 247, 151, 248])
BASE = (3, 2, 4, 5, 6, 7, 8, 9, 10, 12, 16, 24, 40, 72, 136, 264)
EXTRA = (0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 3, 4, 5, 6, 7, 8)


class Ms14FormatError(ValueError):
    """The file is not a valid compressed Multisim container."""


def _lengths(rep):
    lengths = []
    for b in rep:
        lengths += [b & 15] * ((b >> 4) + 1)
    return lengths


def _decode_table(rep):
    lengths = _lengths(rep)
    count = [0] * 14
    for l in lengths:
        count[l] += 1
    offs = [0] * 15
    for i in range(1, 14):
        offs[i + 1] = offs[i] + count[i]
    symbol = [0] * len(lengths)
    for s, l in enumerate(lengths):
        if l:
            symbol[offs[l]] = s
            offs[l] += 1
    return count, symbol


def _encode_table(rep):
    lengths = _lengths(rep)
    table, code = {}, 0
    for l in range(1, 14):
        for s, sl in enumerate(lengths):
            if sl == l:
                table[s] = (code, l)
                code += 1
        code <<= 1
    return table


_LIT_D, _LEN_D, _DIST_D = _decode_table(LITLEN), _decode_table(LENLEN), _decode_table(DISTLEN)
_LIT_E, _LEN_E, _DIST_E = _encode_table(LITLEN), _encode_table(LENLEN), _encode_table(DISTLEN)
_LEN_SYMBOL = {}
for _sym in range(16):
    for _extra in range(1 << EXTRA[_sym]):
        _LEN_SYMBOL.setdefault(BASE[_sym] + _extra, _sym)


def explode(data: bytes) -> bytes:
    """Decompress one PKWARE DCL block."""
    pos, buf, cnt, size = 0, 0, 0, len(data)

    def bits(n):
        nonlocal pos, buf, cnt
        while cnt < n:
            if pos >= size:
                raise Ms14FormatError("compressed block ended early")
            buf |= data[pos] << cnt
            pos += 1
            cnt += 8
        value = buf & ((1 << n) - 1)
        buf >>= n
        cnt -= n
        return value

    def decode(table):
        count, symbol = table
        code = first = index = 0
        for length in range(1, 14):
            code |= bits(1) ^ 1
            c = count[length]
            if code < first + c:
                return symbol[index + (code - first)]
            index += c
            first = (first + c) << 1
            code <<= 1
        raise Ms14FormatError("invalid Huffman code")

    coded, dict_bits = bits(8), bits(8)
    if coded not in (0, 1) or dict_bits not in (4, 5, 6):
        raise Ms14FormatError(f"unsupported DCL header {coded}/{dict_bits}")
    out = bytearray()
    while True:
        if bits(1):
            sym = decode(_LEN_D)
            length = BASE[sym] + bits(EXTRA[sym])
            if length == END_CODE:
                return bytes(out)
            shift = 2 if length == 2 else dict_bits
            dist = (decode(_DIST_D) << shift) + bits(shift) + 1
            if dist > len(out):
                raise Ms14FormatError("match reaches before the start of the block")
            for _ in range(length):
                out.append(out[-dist])
        else:
            out.append(decode(_LIT_D) if coded else bits(8))


def implode(data: bytes) -> bytes:
    """Compress one block with coded literals and a 4K dictionary, as Multisim's own files do."""
    out = bytearray([1, DICT_BITS])
    buf = cnt = 0

    def raw(value, n):
        nonlocal buf, cnt
        buf |= value << cnt
        cnt += n
        while cnt >= 8:
            out.append(buf & 255)
            buf >>= 8
            cnt -= 8

    def huff(entry):
        code, length = entry
        for i in range(length - 1, -1, -1):
            raw(((code >> i) & 1) ^ 1, 1)

    def emit_length(length):
        sym = _LEN_SYMBOL[length]
        raw(1, 1)
        huff(_LEN_E[sym])
        raw(length - BASE[sym], EXTRA[sym])

    heads = {}
    i, n = 0, len(data)
    while i < n:
        best_len = best_dist = 0
        if i + 3 <= n:
            limit = min(MAX_LEN, n - i)
            for j in reversed(heads.get(data[i : i + 3], ())[-32:]):
                d = i - j
                if d > MAX_DIST:
                    break
                l = 3
                while l < limit and data[j + l] == data[i + l]:
                    l += 1
                if l > best_len:
                    best_len, best_dist = l, d
        step = 1
        if best_len >= 3:
            emit_length(best_len)
            d = best_dist - 1
            huff(_DIST_E[d >> DICT_BITS])
            raw(d & ((1 << DICT_BITS) - 1), DICT_BITS)
            step = best_len
        else:
            raw(0, 1)
            huff(_LIT_E[data[i]])
        for k in range(i, min(i + step, n - 2)):
            heads.setdefault(data[k : k + 3], []).append(k)
        i += step
    emit_length(END_CODE)
    if cnt:
        out.append(buf & 255)
    return bytes(out)


def decode(raw: bytes) -> bytes:
    """Return the XML held in .ms14 bytes. Plain XML is returned unchanged."""
    if not raw.startswith(MAGIC):
        if PLAIN_MARKER in raw[:400]:
            return raw
        raise Ms14FormatError("not a Multisim 14 circuit file")
    off = len(MAGIC)
    if len(raw) < off + 8:
        raise Ms14FormatError("file header is truncated")
    total, _ = struct.unpack_from("<II", raw, off)
    if total > MAX_TOTAL:
        raise Ms14FormatError(f"declared size {total} is too large")
    off += 8
    out = bytearray()
    while off < len(raw):
        if off + 8 > len(raw):
            raise Ms14FormatError("block header is truncated")
        usize, csize = struct.unpack_from("<II", raw, off)
        off += 8
        if off + csize > len(raw):
            raise Ms14FormatError("block data is truncated")
        block = explode(raw[off : off + csize])
        if len(block) != usize:
            raise Ms14FormatError(f"block size {len(block)} does not match header {usize}")
        out += block
        off += csize
    if len(out) != total:
        raise Ms14FormatError(f"decoded size {len(out)} does not match header {total}")
    return bytes(out)


def encode(xml: bytes) -> bytes:
    """Return .ms14 bytes for the given XML."""
    out = bytearray(MAGIC)
    out += struct.pack("<II", len(xml), 0)
    for off in range(0, len(xml), BLOCK_SIZE):
        block = xml[off : off + BLOCK_SIZE]
        packed = implode(block)
        out += struct.pack("<II", len(block), len(packed)) + packed
    return bytes(out)


def read_xml(path: str | Path) -> str:
    """Decode a circuit file. latin-1 keeps every byte, so edited text re-encodes exactly."""
    return decode(Path(path).read_bytes()).decode("latin-1")


def write_xml(path: str | Path, xml: str) -> None:
    Path(path).write_bytes(encode(xml.encode("latin-1")))
