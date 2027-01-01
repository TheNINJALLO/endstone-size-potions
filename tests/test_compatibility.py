import struct
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from endstone_size_potions.collisions import Collisions
from endstone_size_potions.compatibility import client_matches_protocol, select_native_profile
from endstone_size_potions.native_backend import NativeError, Shape
from endstone_size_potions.protocol import (
    ProtocolError, add_player_runtime_id, encode_size, parse_actor_data,
    remove_actor_unique_id, resolve_wire_protocol, rewrite_size,
)


@pytest.mark.parametrize("version,server,protocol,slot", [
    ("0.11.19", "1.26.71.1", 2259, 76),
    ("0.11.19", "26.71", 2259, 76),
    ("0.11.18", "1.26.71.1", 2259, 76),
    ("0.11.18", "26.71", 2259, 76),
    ("0.11.11", "1.26.51", 2193, 75),
    ("0.11.10", "26.45", 2169, 75),
])
def test_native_profiles(version, server, protocol, slot):
    assert select_native_profile(version, server, protocol).lookup_slot == slot
    assert client_matches_protocol(server, protocol)
    assert resolve_wire_protocol(protocol) == 2168


def test_new_sdk_profile_is_bound_to_the_reviewed_build():
    profile = select_native_profile("0.11.19", "26.71", 2259)
    assert profile.source_commit == "25983c3ab0504aff5f6eaa0b08b3b50693db3c28"
    for runtime in [("0.11.19", "26.70", 2259), ("0.11.19", "26.71", 2193),
                    ("0.11.20", "26.71", 2259), ("0.11.19", "26.71", 2259.0)]:
        with pytest.raises(ValueError):
            select_native_profile(*runtime)


def test_protocol_and_native_abi_are_distinct():
    assert client_matches_protocol("1.26.70.2", 2259)
    for version in ("26.72", "26.6", "26.71preview", "", "26.51"):
        assert not client_matches_protocol(version, 2259)
    for v, b, p in [("0.11.18", "26.70", 2259), ("0.11.17", "26.71", 2259),
                    ("0.11.18", "26.71", 2193), ("0.11.18", "26.71", 2259.0)]:
        with pytest.raises(ValueError):
            select_native_profile(v, b, p)
    with pytest.raises(ProtocolError):
        resolve_wire_protocol(2260)


def test_2259_metadata_wire_and_preservation():
    # runtime ID 300, three float fields, empty properties and tick 99
    body = bytes.fromhex("ac02 03 26 03 03 0000003f 35 03 03 9a99993e 36 03 03 6666663f 00 00 63")
    assert encode_size(300, 0.5, 99, dimensions=(0.3, 0.9), protocol_version=2259) == body
    assert add_player_runtime_id(bytes(16) + b"\x03Bob\xac\x02") == 300
    assert remove_actor_unique_id(b"\x03") == -2
    # Preserve a custom name and existing properties when changing size.
    name = b"\x04\x04\x04\x04Alex"
    tail = bytes.fromhex("01 08 06 01 02 0000803f 63")
    packet = b"\xac\x02\x01" + name + tail
    new, old = rewrite_size(packet, 2, dimensions=(1.2, 3.6), protocol_version=2259)
    assert old.runtime_id == 300 and old.tick == 99
    assert new.startswith(b"\xac\x02\x04" + name) and new.endswith(tail)
    decoded = parse_actor_data(new, protocol_version=2259)
    floats = {e.key: struct.unpack_from("<f", new, e.value_start)[0] for e in decoded.entries if e.kind == 3}
    assert floats == pytest.approx({38: 2.0, 53: 1.2, 54: 3.6})
    with pytest.raises(ProtocolError):
        rewrite_size(body[:-1], 0.5, dimensions=(0.3, 0.9), protocol_version=2259)


def test_clearance_blocked_growth_and_pending_reset():
    c = Collisions(None)
    backend = c.backend = Mock()
    c.turn_on()
    dim = NS(name="overworld", loaded_chunks=[NS(x=0, z=0)])
    player = NS(unique_id="abc", runtime_id=44, dimension=dim, location=NS(x=5, y=20, z=5))
    dim.get_block_at = lambda x, y, z: NS(type="minecraft:air")
    def resize(_, w, h, *, queue):
        s = Shape((5-w/2, 20., 5-w/2), (5+w/2, 20.+h, 5+w/2), w, h, 44)
        backend.inspect.return_value = s
        return s
    backend.resize.side_effect = resize
    resize(player, 0.6, 1.8, queue=True)
    c.apply(player, 0.5)
    assert c.states["abc"].network_dimensions == (0.3, 0.9)
    dim.get_block_at = lambda x, y, z: NS(type="minecraft:stone" if y > 20 else "minecraft:air")
    with pytest.raises(NativeError, match="clear air"):
        c.apply(player, 2)
    assert not c.reset(player)
    assert c.states["abc"].pending_reset
    assert backend.resize.call_count == 1
    dim.get_block_at = lambda x, y, z: NS(type="minecraft:air")
    assert c.reset(player)
    assert not c.states and c.retired_dimensions[44] == (0.6, 1.8)
