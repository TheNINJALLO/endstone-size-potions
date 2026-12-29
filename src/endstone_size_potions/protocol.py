"""Bounded Bedrock entity metadata codec for protocols 2168, 2169, 2193 and 2259.

Endstone exposes the packet *body*, without its game-packet header. Visual-only mode changes scale; native mode also updates bounding-box metadata.
Unrelated metadata and the property/tick tail stay intact.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import struct
from types import MappingProxyType

# 2169 (26.45) is explicitly wire-identical to 2168 in Endweave's
# version.h; its handler.h checks the alias against the generated schema.
# 2193 and 2259 share the packet surfaces used here: SetActorData body,
# AddPlayer runtime-ID prefix, RemoveActor body, and the metadata pose flags.
# Cloudburst v2193 inherits their serializers and metadata helper from v2168.
# The AddPlayer changes in 2259 do not touch its runtime ID prefix.
PROTOCOL_VERSION = 2168  # Canonical wire format, NOT the latest server protocol.
PROTOCOL_WIRE_FORMATS = MappingProxyType({2168: 2168, 2169: 2168, 2193: 2168, 2259: 2168})
SUPPORTED_PROTOCOLS = tuple(PROTOCOL_WIRE_FORMATS)
SUPPORTED_PROTOCOL_DESCRIPTION = "2168 (26.40-26.44), 2169 (26.45), 2193 (26.50-26.51), 2259 (26.70-26.71)"
SET_ACTOR_DATA = 39
ADD_PLAYER = 12
REMOVE_ACTOR = 14
SCALE_ID = 38
FLOAT_TYPE = 3
MAX_PACKET_BYTES = 1_048_576
MAX_ENTRIES = 512
MAX_STRING_BYTES = 262_144
MAX_NBT_NODES = 8192


class ProtocolError(ValueError):
    """An unsupported, malformed, truncated, or over-budget packet."""


def resolve_wire_protocol(protocol_version: int) -> int:
    """Select the verified size-metadata codec only; reject unknown protocols."""
    if type(protocol_version) is not int:
        raise ProtocolError("server protocol must be an integer")
    wire = PROTOCOL_WIRE_FORMATS.get(protocol_version)
    if wire is None:
        raise ProtocolError(
            f"Unsupported server protocol {protocol_version}; supported protocols: "
            f"{SUPPORTED_PROTOCOL_DESCRIPTION}."
        )
    return wire


def uvarint(value: int, bits: int = 64) -> bytes:
    if type(value) is not int or value < 0 or value >= (1 << bits):
        raise ProtocolError(f"value is outside unsigned {bits}-bit range")
    out = bytearray()
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


class Reader:
    def __init__(self, data: bytes):
        if not isinstance(data, bytes) or len(data) > MAX_PACKET_BYTES:
            raise ProtocolError("invalid packet size or type")
        self.data = data
        self.pos = 0
        self.nodes = 0

    def take(self, count: int) -> bytes:
        if count < 0 or count > len(self.data) - self.pos:
            raise ProtocolError("truncated packet")
        begin = self.pos
        self.pos += count
        return self.data[begin:self.pos]

    def uint(self, bits: int = 32) -> int:
        result = 0
        for shift in range(0, bits, 7):
            byte = self.take(1)[0]
            result |= (byte & 0x7F) << shift
            if not byte & 0x80:
                if result >= (1 << bits):
                    raise ProtocolError("varint overflow")
                return result
        raise ProtocolError("unterminated or overflowing varint")

    def sint(self, bits: int = 32) -> int:
        value = self.uint(bits)
        return (value >> 1) ^ -(value & 1)

    def string(self, limit: int = MAX_STRING_BYTES) -> bytes:
        count = self.uint()
        if count > limit:
            raise ProtocolError("string exceeds parser budget")
        return self.take(count)

    def bounded_count(self, limit: int = MAX_ENTRIES) -> int:
        count = self.uint()
        if count > limit:
            raise ProtocolError("entry count exceeds parser budget")
        return count

    def nbt_root(self) -> None:
        kind = self.take(1)[0]
        if kind != 10:
            raise ProtocolError("metadata NBT root is not a compound")
        self.string()
        self.nbt_payload(kind, 0)

    def nbt_payload(self, kind: int, depth: int) -> None:
        self.nodes += 1
        if depth > 32 or self.nodes > MAX_NBT_NODES:
            raise ProtocolError("NBT depth or node budget exceeded")
        if kind in (1, 2, 5, 6):
            self.take({1: 1, 2: 2, 5: 4, 6: 8}[kind])
        elif kind == 3:
            self.uint(32)
        elif kind == 4:
            self.uint(64)
        elif kind == 8:
            self.string()
        elif kind in (7, 9, 11, 12):
            element = self.take(1)[0] if kind == 9 else 0
            count = self.sint(32)
            if count < 0 or count > MAX_NBT_NODES:
                raise ProtocolError("invalid or over-budget NBT array")
            if kind == 7:
                self.take(count)
            elif kind == 9:
                if element == 0 and count:
                    raise ProtocolError("nonempty END-tag list")
                for _ in range(count):
                    self.nbt_payload(element, depth + 1)
            else:
                for _ in range(count):
                    self.uint(32 if kind == 11 else 64)
        elif kind == 10:
            while True:
                child = self.take(1)[0]
                if child == 0:
                    break
                self.string()
                self.nbt_payload(child, depth + 1)
        else:
            raise ProtocolError(f"unsupported NBT tag {kind}")


@dataclass(frozen=True)
class Entry:
    key: int
    kind: int
    start: int
    value_start: int
    end: int


@dataclass(frozen=True)
class ActorData:
    runtime_id: int
    entries: tuple[Entry, ...]
    count_start: int
    entries_start: int
    tail_start: int
    tick: int

    def scale(self, payload: bytes) -> float | None:
        for entry in self.entries:
            if entry.key == SCALE_ID:
                if entry.kind != FLOAT_TYPE:
                    raise ProtocolError("scale is not float metadata")
                return struct.unpack_from("<f", payload, entry.value_start)[0]
        return None


def parse_actor_data(payload: bytes, *, tagged: bool = True,
                     protocol_version: int = PROTOCOL_VERSION) -> ActorData:
    resolve_wire_protocol(protocol_version)
    r = Reader(payload)
    runtime_id = r.uint(64)
    count_start = r.pos
    count = r.bounded_count()
    entries_start = r.pos
    entries: list[Entry] = []
    keys: set[int] = set()
    for _ in range(count):
        start = r.pos
        key = r.uint()
        kind = r.uint()
        if key in keys:
            raise ProtocolError("duplicate metadata key")
        keys.add(key)
        if kind > 8:
            raise ProtocolError(f"unknown metadata type {kind}")
        # Protocol 2168 added the restated uint8 type inside each variant.
        if tagged and r.take(1)[0] != kind:
            raise ProtocolError("metadata variant/type mismatch")
        value_start = r.pos
        if kind in (0, 1, 3, 8):
            r.take({0: 1, 1: 2, 3: 4, 8: 12}[kind])
        elif kind == 2:
            r.uint(32)
        elif kind == 4:
            r.string()
        elif kind == 5:
            r.nbt_root()
        elif kind == 6:
            r.uint(32)
            r.uint(32)
            r.uint(32)
        elif kind == 7:
            r.uint(64)
        entries.append(Entry(key, kind, start, value_start, r.pos))
    tail_start = r.pos
    for _ in range(r.bounded_count()):
        r.uint(32)  # Integer property index.
        r.uint(32)  # Zigzag-encoded property value, preserved byte-for-byte.
    for _ in range(r.bounded_count()):
        r.uint(32)
        r.take(4)
    tick = r.uint(64)
    if r.pos != len(payload):
        raise ProtocolError("unexpected bytes after SetActorData body")
    return ActorData(runtime_id, tuple(entries), count_start, entries_start, tail_start, tick)


def checked_scale(scale: float) -> float:
    if isinstance(scale, bool) or not isinstance(scale, (int, float)):
        raise ProtocolError("scale must be a number")
    if not math.isfinite(scale) or not 0.1 <= scale <= 8.0:
        raise ProtocolError("scale must be finite and between 0.1 and 8.0")
    return float(scale)


def scale_entry(scale: float, *, tagged: bool = True) -> bytes:
    prefix = uvarint(SCALE_ID, 32) + uvarint(FLOAT_TYPE, 32)
    if tagged:
        prefix += bytes((FLOAT_TYPE,))
    return prefix + struct.pack("<f", checked_scale(scale))


def encode_scale(runtime_id: int, scale: float, tick: int = 0, *, tagged: bool = True,
                 protocol_version: int = PROTOCOL_VERSION) -> bytes:
    """An update containing only scale, empty property lists, and the last tick."""
    resolve_wire_protocol(protocol_version)
    return (uvarint(runtime_id) + b"\x01" + scale_entry(scale, tagged=tagged)
            + b"\x00\x00" + uvarint(tick))


def rewrite_scale(payload: bytes, scale: float, *, tagged: bool = True,
                  protocol_version: int = PROTOCOL_VERSION) -> tuple[bytes, ActorData]:
    """Validate the whole packet and replace/append only scale. Never erase flags."""
    parsed = parse_actor_data(payload, tagged=tagged, protocol_version=protocol_version)
    replacement = struct.pack("<f", checked_scale(scale))
    for entry in parsed.entries:
        if entry.key == SCALE_ID:
            if entry.kind != FLOAT_TYPE:
                raise ProtocolError("scale is not float metadata")
            return (payload[:entry.value_start] + replacement + payload[entry.end:], parsed)
    if len(parsed.entries) >= MAX_ENTRIES:
        raise ProtocolError("no metadata budget left for scale")
    updated = (payload[:parsed.count_start] + uvarint(len(parsed.entries) + 1, 32)
               + payload[parsed.entries_start:parsed.tail_start] + scale_entry(scale, tagged=tagged)
               + payload[parsed.tail_start:])
    return updated, parsed


def actor_data_runtime_id(payload: bytes) -> int:
    return Reader(payload).uint(64)


def add_player_runtime_id(payload: bytes) -> int:
    """Read only the stable prefix. The held item and spawn packet stay untouched."""
    r = Reader(payload)
    r.take(16)  # Bedrock UUID.
    r.string(1024)  # Username.
    return r.uint(64)


def remove_actor_unique_id(payload: bytes) -> int:
    r = Reader(payload)
    value = r.sint(64)
    if r.pos != len(payload):
        raise ProtocolError("unexpected RemoveActor tail")
    return value

BOUNDING_BOX_WIDTH_ID = 53
BOUNDING_BOX_HEIGHT_ID = 54

def checked_dimension(value: float) -> float:
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not 0.05<=value<=32:
        raise ProtocolError('bounding-box dimension must be finite and between 0.05 and 32')
    return float(value)

def float_entry(key: int, value: float, *, tagged: bool=True) -> bytes:
    return uvarint(key,32)+uvarint(FLOAT_TYPE,32)+(bytes((FLOAT_TYPE,)) if tagged else b'')+struct.pack('<f',value)

def encode_size(runtime_id: int, scale: float, tick: int=0, *, dimensions=None,
                tagged: bool=True, protocol_version: int=PROTOCOL_VERSION) -> bytes:
    if dimensions is None:
        return encode_scale(runtime_id,scale,tick,tagged=tagged,protocol_version=protocol_version)
    resolve_wire_protocol(protocol_version)
    width,height=map(checked_dimension,dimensions)
    return (uvarint(runtime_id)+b'\x03'+scale_entry(scale,tagged=tagged)
            +float_entry(BOUNDING_BOX_WIDTH_ID,width,tagged=tagged)
            +float_entry(BOUNDING_BOX_HEIGHT_ID,height,tagged=tagged)+b'\0\0'+uvarint(tick))

def rewrite_size(payload: bytes, scale: float, *, dimensions=None, tagged: bool=True,
                 protocol_version: int=PROTOCOL_VERSION) -> tuple[bytes,ActorData]:
    if dimensions is None:
        return rewrite_scale(payload,scale,tagged=tagged,protocol_version=protocol_version)
    width,height=map(checked_dimension,dimensions)
    wanted={SCALE_ID:checked_scale(scale),BOUNDING_BOX_WIDTH_ID:width,BOUNDING_BOX_HEIGHT_ID:height}
    parsed=parse_actor_data(payload,tagged=tagged,protocol_version=protocol_version)
    chunks=[]
    for entry in parsed.entries:
        if entry.key in wanted:
            if entry.kind!=FLOAT_TYPE:
                raise ProtocolError('scale/bounding-box metadata has an unexpected type')
            chunks.append(payload[entry.start:entry.value_start]+struct.pack('<f',wanted.pop(entry.key)))
        else:
            chunks.append(payload[entry.start:entry.end])
    count=len(parsed.entries)+len(wanted)
    if count>MAX_ENTRIES:
        raise ProtocolError('no metadata budget left for size dimensions')
    chunks.extend(float_entry(k,v,tagged=tagged) for k,v in wanted.items())
    return (payload[:parsed.count_start]+uvarint(count,32)+b''.join(chunks)+payload[parsed.tail_start:],parsed)

# Only read these bits to defer stale dimension overrides. Never set/clear them.
# ActorFlags definitions checked through Endstone v0.11.18.
POSE_FLAG_WORDS = {
    0: ((1, 'sneaking'), (2, 'riding'), (32, 'gliding'), (57, 'swimming')),
    92: ((76 - 64, 'sleeping'), (114 - 64, 'crawling')),
}


def pose_metadata_conflicts(payload: bytes, flags: dict[str, bool], *,
                            protocol_version: int = PROTOCOL_VERSION) -> bool:
    """True when an outgoing pose flag differs from our last native sample.

    Pure byte parsing only. A conflict releases the cached width/height rewrite
    until the server-thread controller samples the new pose. Unrelated bits,
    input packets, and all flag bytes stay untouched.
    """
    parsed = parse_actor_data(payload, protocol_version=protocol_version)
    for entry in parsed.entries:
        relevant = POSE_FLAG_WORDS.get(entry.key)
        if relevant is None:
            continue
        if entry.kind != 7:
            raise ProtocolError('actor pose flags are not long metadata')
        reader = Reader(payload)
        reader.pos = entry.value_start
        word = reader.sint(64) & ((1 << 64) - 1)
        for bit, label in relevant:
            if label in flags and bool(word & (1 << bit)) != flags[label]:
                return True
    return False
