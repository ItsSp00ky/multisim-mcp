import glob
import os
import struct
from pathlib import Path

import pytest

from mcp_multisim import codec, parts

sample_files = sorted(glob.glob(str(parts.SAMPLES) + "/**/*.ms14", recursive=True))


def test_block_round_trip_covers_literals_matches_and_long_runs():
    data = bytes(range(256)) * 3 + b"abc" * 500 + b"z" * 2000 + os.urandom(800)
    assert codec.explode(codec.implode(data)) == data


def test_empty_xml_round_trip():
    assert codec.decode(codec.encode(b"")) == b""


def test_multi_block_files_split_at_block_size():
    data = b"<a>" + b"x1y2" * 300_000 + b"</a>"
    raw = codec.encode(data)
    first = struct.unpack_from("<I", raw, len(codec.MAGIC) + 8)[0]
    assert first == codec.BLOCK_SIZE
    assert codec.decode(raw) == data


def test_plain_xml_passes_through():
    xml = b'<?xml version="1.0"?>\n<MSMElectronicsWorkbench Schema="67"/>'
    assert codec.decode(xml) == xml


@pytest.mark.parametrize(
    "raw",
    [b"not a circuit", codec.MAGIC, codec.MAGIC + struct.pack("<II", 5, 0) + struct.pack("<II", 5, 900)],
)
def test_bad_files_raise_format_error(raw):
    with pytest.raises(codec.Ms14FormatError):
        codec.decode(raw)


def test_read_and_write_keep_every_byte(tmp_path):
    xml = '<?xml version="1.0"?><MSMElectronicsWorkbench note="\xb5F \xa9"/>'
    path = tmp_path / "c.ms14"
    codec.write_xml(path, xml)
    assert codec.read_xml(path) == xml


@pytest.mark.skipif(not sample_files, reason="Multisim samples are not installed")
@pytest.mark.slow
def test_every_ni_sample_round_trips():
    checked = failures = 0
    for f in sample_files:
        xml = codec.decode(Path(f).read_bytes())
        if codec.decode(codec.encode(xml)) != xml:
            failures += 1
        checked += 1
    assert checked > 100
    assert failures == 0
