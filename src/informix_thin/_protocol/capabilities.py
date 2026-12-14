"""The capability bits that decide the shape of several messages."""

from __future__ import annotations

# The client's capability vectors. The ninth byte asks for bits 69 and 70 (rows over 32 KB
# and 8-byte row ids); Informix 15 garbles some fetches when it is missing.
CLIENT_PROTOCOLS = bytes((0xFF, 0xFC, 0x7F, 0xFC, 0x3C, 0x8C, 0xAA, 0x97))
CLIENT_PROTOCOLS_EXTENDED = CLIENT_PROTOCOLS + b"\x06"


def _version_bits(version: str) -> tuple[int, ...]:
    # Ordinal string comparison, as the reference driver does it.
    if version == "9.03":
        return (4, 3, 2, 49, 0, 51)
    if version >= "9.02":
        return (3, 2, 49, 0, 51)
    if version >= "9.00":
        return (2, 49, 0, 51)
    if version >= "8.40":
        return (49, 0, 51, 18)
    if version >= "8.20":
        return (49, 0, 51)
    if version >= "8.10":
        return (49, 0)
    if "7.31" <= version <= "7.z":
        return (50, 9, 49, 6, 1, 0, 51)
    if "7.30" <= version <= "7.z":
        return (9, 49, 6, 1, 0, 51)
    if "7.23" <= version <= "7.z":
        return (6, 1, 49, 0, 51)
    if "7.22" <= version <= "7.z":
        return (1, 49, 0, 51)
    if "7.20" <= version <= "7.z":
        return (49, 0, 51)
    if version >= "7.00":
        return (49, 0)
    if version >= "6.00":
        return (0,)
    return ()


class Capabilities:
    __slots__ = (
        "bits",
        "extended_descriptor",
        "fetch_array",
        "varchar_varlen",
        "offset32",
        "named_parameters",
        "bigint",
        "long_text",
        "fetch_buffer32",
        "large_tuple",
        "long_rowid",
    )

    def __init__(self, bits: frozenset[int] = frozenset()) -> None:
        self.bits = bits
        self.extended_descriptor = 2 in bits
        self.fetch_array = 8 in bits or 9 in bits
        self.varchar_varlen = 13 in bits
        self.offset32 = 50 in bits
        self.named_parameters = 52 in bits
        self.bigint = 54 in bits
        self.long_text = 62 in bits  # 4-byte statement length and error offset
        self.fetch_buffer32 = 63 in bits or 18 in bits
        self.large_tuple = 69 in bits
        self.long_rowid = 70 in bits

    @classmethod
    def negotiate(cls, version: str, server_vector: bytes, large_requested: bool) -> Capabilities:
        bits = set(_version_bits(version))
        for i, byte in enumerate(server_vector[:9]):
            for j in range(8):
                if byte & (0x80 >> j):
                    bits.add(8 * i + j)
        if not large_requested:
            # Informix 15 sets these even when the client did not ask, and then keeps the
            # classic layouts.
            bits.discard(69)
            bits.discard(70)
        return cls(frozenset(bits))
