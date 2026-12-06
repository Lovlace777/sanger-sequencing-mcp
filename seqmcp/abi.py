"""Read only ABIF base calls/qualities; no native numerical runtime required."""
import struct


def read_basecalls(raw: bytes):
    if len(raw) < 34 or raw[:4] != b"ABIF":
        raise ValueError("Invalid ABIF signature")
    directory = struct.unpack_from(">4sIHHIIII", raw, 6)
    element_size, count, offset = directory[3], directory[4], directory[6]
    if element_size < 28 or count > 100000 or offset + count * element_size > len(raw):
        raise ValueError("Invalid ABIF directory")
    tags = {}
    for index in range(count):
        start = offset + index * element_size
        name, number, kind, size, elements, data_size, data_offset, _ = struct.unpack_from(">4sIHHIIII", raw, start)
        if name not in (b"PBAS", b"PCON") or number not in (1, 2):
            continue
        if data_size <= 4:
            data_offset = start + 20
        if data_offset + data_size > len(raw) or elements * size != data_size:
            raise ValueError("Invalid ABIF data bounds")
        if size != 1:
            raise ValueError("Unexpected ABIF basecall element size")
        tags[(name, number)] = raw[data_offset:data_offset + data_size]
    version = 2 if (b"PBAS", 2) in tags else 1
    if (b"PBAS", version) not in tags:
        raise ValueError("ABIF base calls missing")
    sequence = tags[(b"PBAS", version)].decode("ascii").rstrip("\0")
    qualities = list(tags.get((b"PCON", version), b""))
    if qualities and len(qualities) != len(sequence):
        raise ValueError("ABIF sequence and quality lengths differ")
    return sequence, qualities
