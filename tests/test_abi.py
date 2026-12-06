import struct

import pytest

from seqmcp.abi import read_basecalls


def sample():
    # Two inline directory values, PBAS2 and PCON2.
    root = struct.pack(">4sIHHIIII", b"tdir", 1, 1023, 28, 2, 56, 34, 0)
    entries = b""
    for name, value in ((b"PBAS", b"ACGT"), (b"PCON", bytes([10, 20, 30, 40]))):
        entries += struct.pack(">4sIHHII", name, 2, 2, 1, 4, 4) + value + bytes(4)
    return b"ABIF" + struct.pack(">H", 101) + root + entries


def test_inline_data():
    assert read_basecalls(sample()) == ("ACGT", [10, 20, 30, 40])


def test_truncated_directory():
    with pytest.raises(ValueError):
        read_basecalls(sample()[:-5])


def test_wrong_file_type():
    with pytest.raises(ValueError):
        read_basecalls(b"not an abi file")
