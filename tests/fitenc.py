"""A minimal FIT encoder (synthetic files only), shared by the FIT tests."""

import struct
from datetime import datetime

from fitdecode.utils import compute_crc

FIT_EPOCH = 631065600  # 1989-12-31T00:00:00Z


def encode_fit(msgs: list[tuple[int, list[tuple[int, int, str, object]]]]) -> bytes:
    """msgs: (global message number, [(field number, base type, struct format, value)])."""
    body = b""
    for gnum, fields in msgs:
        body += struct.pack("<BBBHB", 0x40, 0, 0, gnum, len(fields))
        for num, base, fmt, _ in fields:
            body += struct.pack("<BBB", num, struct.calcsize("<" + fmt), base)
        body += b"\x00" + b"".join(
            struct.pack("<" + fmt, *(v if isinstance(v, tuple) else (v,))) for _, _, fmt, v in fields)
    header = struct.pack("<BBHI4s", 14, 0x20, 2132, len(body), b".FIT")
    header += struct.pack("<H", compute_crc(header))
    out = header + body
    return out + struct.pack("<H", compute_crc(out))


def fit_ts(iso: str) -> int:
    return int(datetime.fromisoformat(iso).timestamp()) - FIT_EPOCH
