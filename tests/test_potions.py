"""Run form callbacks and potion events against Endstone's real form/NBT types."""
import hashlib
import hmac
import json
from types import SimpleNamespace as NS
from unittest.mock import Mock
from uuid import uuid4

import pytest
from endstone import Player
from endstone.form import ModalForm, Slider
from endstone.nbt import CompoundTag, StringTag

from endstone_size_potions import plugin
from endstone_size_potions.menu import GiveMenu
from endstone_size_potions.native_backend import NativeBackend, NativeError
from endstone_size_potions.settings import Settings
from endstone_size_potions.tokens import MARKER, Potion, make_marker, read_marker


class Item:
    def __init__(self, name="minecraft:potion", amount=1, data=0):
        self.type = NS(id=name)
        self.amount, self.data = amount, data
        self.item_meta = NS()
        self.nbt = CompoundTag({})

    def set_item_meta(self, meta):
        self.item_meta = meta
        return True


class Inventory(list):
    slots = 36

    def add_item(self, item):
        if len(self) >= self.slots:
            return {0: item}
        self.append(item)
        return {}


def player(name, runtime_id, admin=False):
    p = Mock(spec=Player)
    p.name, p.unique_id, p.runtime_id, p.id = name, uuid4(), runtime_id, -runtime_id
    p.game_version, p.is_valid = "1.26.71", True
    p.inventory, p.dimension = Inventory(), NS(name="overworld")
    p.has_permission.side_effect = lambda key: key != plugin.ADMIN or admin
    return p


class Harness(plugin.SizePotionsPlugin):
    data_folder = None
    server = None
    logger = None

    def register_events(self, listener):
        pass


@pytest.fixture
def game(monkeypatch, tmp_path):
    # The compiled callback requires a real server-owned Player. Capture the
    # Python function just before Endstone wraps it, still building a real form.
    build_form = GiveMenu.form

    def form(menu, callback):
        admin.submit_form = callback
        return build_form(menu, callback)

    monkeypatch.setattr(GiveMenu, "form", form)
    monkeypatch.setattr(plugin, "ItemStack", Item)
    monkeypatch.setattr(NativeBackend, "discover", Mock(side_effect=NativeError("no native runtime")))
    admin = player("Admin", 12, True)
    guest = player("Name With Spaces", 99)
    online = [guest, admin]
    p = Harness()
    p.data_folder = tmp_path
    p.server = NS(protocol_version=2259, online_players=online, scheduler=Mock(),
                  get_player=lambda uid: next((x for x in online if x.unique_id == uid), None))
    p.logger = Mock()
    p.on_enable()
    assert p._ready and not p._collisions.enabled
    yield p, admin, guest
    assert not p.logger.error.called, p.logger.error.call_args_list
    p.on_disable()


def command(p, sender, *args, name="sizepotions"):
    assert p.on_command(sender, NS(name=name), list(args))


def menu(p, admin, *args):
    command(p, admin, *args)
    form = admin.send_form.call_args.args[0]
    assert isinstance(form, ModalForm)
    return form


def drink(p, player, item):
    e = NS(item=item, player=player, is_cancelled=False)
    p.on_consume_check(e)
    p.on_consume_finished(e)
    p._tick()
    return e


def test_menu_give_and_drink_exact_size(game):
    p, admin, guest = game
    form = menu(p, admin)
    size, recipient, count, custom = form.controls
    assert recipient.options == ["Me (Admin)", guest.name]
    assert isinstance(count, Slider) and count.default_value == 1 and count.max == 36
    assert size.options[size.default_index].startswith("0.5x")
    assert custom.default_value in (None, "")
    index = next(i for i, s in enumerate(size.options) if s.startswith("0.75x"))
    p.server.online_players.reverse()
    admin.submit_form(admin, json.dumps([index, 1, 2.0, ""]))
    assert len(guest.inventory) == 2 and not admin.inventory
    item = guest.inventory[0]
    assert "0.75x" in item.item_meta.display_name
    assert not drink(p, guest, item).is_cancelled
    effect = p._book.effects[str(guest.unique_id)]
    assert effect.scale == 0.75 and effect.source == "shrink"
    p._tick()
    guest.send_packet.assert_called()
    admin.send_packet.assert_called()
    assert drink(p, guest, item).is_cancelled  # cooldown
    assert not drink(p, guest, Item("minecraft:milk_bucket")).is_cancelled
    assert not p._book.effects


@pytest.mark.parametrize("size", [0.25, 0.5, 0.625, 1.0, 1.5, 2.0, 3.75, 4.0])
def test_custom_size_self_and_normal_reset(game, size):
    p, admin, _ = game
    menu(p, admin, "give")
    admin.submit_form(admin, json.dumps([0, 0, 1, f"{size}x"]))
    assert p._potion_info(admin.inventory[0]) == (True, Potion.at(size))
    if size == 1:
        p._apply(admin, 0.5, 120, "command")
    assert not drink(p, admin, admin.inventory[0]).is_cancelled
    if size == 1:
        assert not p._book.effects
    else:
        assert p._book.effects[str(admin.unique_id)].scale == size


def test_nonadmin_permission_revocation_and_offline_target(game):
    p, admin, guest = game
    command(p, guest)
    command(p, guest, "give", "grow")
    assert not guest.inventory and not guest.send_form.called
    menu(p, admin)
    admin.submit_form(guest, '[0,1,1,""]')
    admin.has_permission.side_effect = lambda key: False
    admin.submit_form(admin, '[0,1,1,""]')
    admin.has_permission.side_effect = lambda key: True
    p.server.online_players.remove(guest)
    replacement = player(guest.name, 100)
    p.server.online_players.append(replacement)
    admin.submit_form(admin, '[0,1,1,""]')
    assert not guest.inventory and not replacement.inventory
    assert "offline" in admin.send_message.call_args.args[0]


def test_quantities_and_both_command_forms(game):
    p, admin, guest = game
    guest.inventory.slots = 1
    command(p, admin, 'give grow "Name With Spaces" 3')
    assert "1/3" in admin.send_message.call_args.args[0]
    assert p._potion_info(guest.inventory[0]) == (True, Potion.at(2))
    command(p, admin, "give", "shrink", name="sp")
    command(p, admin, "give", "1.35x", "@s")
    command(p, admin, "give", "reset")
    command(p, admin, "give", "grow", "@s", "37")
    assert [p._potion_info(b)[1] for b in admin.inventory] == [Potion.at(s) for s in (0.5, 1.35, 1)]
    command(p, admin, 'set 2 120 "Name With Spaces"', name="playersize")
    assert p._book.effects[str(guest.unique_id)].scale == 2
    command(p, admin, "reset @a", name="playersize")
    assert not p._book.effects


def test_settings_and_old_forms(game):
    p, admin, _ = game
    menu(p, admin)
    p._settings = Settings(minimum_scale=0.42, shrink_scale=0.45, maximum_scale=2.2, max_give_amount=1)
    admin.submit_form(admin, '[0,0,1,""]')
    admin.submit_form(admin, '[1,0,2,""]')
    assert not admin.inventory
    form = menu(p, admin, "menu")
    assert len(form.controls) == 3
    first = form.controls[0]
    assert first.options[0].startswith("0.42x") and first.options[-1].startswith("2.2x")
    admin.submit_form(admin, json.dumps([first.default_index, 0, ""]))
    item = admin.inventory[0]
    p._settings = Settings(minimum_scale=0.5)
    assert drink(p, admin, item).is_cancelled
    assert not p._book.effects


def test_native_menu_and_preflight(game):
    p, admin, _ = game
    p._settings = Settings(minimum_scale=0.1, maximum_scale=8)
    p._collisions.enabled = True
    form = menu(p, admin)
    labels = form.controls[0].options
    assert labels[0].startswith("0.25x") and labels[-1].startswith("4x")
    admin.submit_form(admin, '[0,0,1,"2.5"]')
    p._collisions.preflight = Mock(side_effect=NativeError("Not enough space"))
    assert drink(p, admin, admin.inventory[0]).is_cancelled
    p._collisions.preflight.assert_called_once_with(admin, 2.5)
    assert not p._book.effects


@pytest.mark.parametrize("bad", [
    "", "null", "{}", "[]", '[true,0,1,""]', '[0,-1,1,""]', '[0,1.5,1,""]', '[55,0,1,""]',
    '[0,0,true,""]', '[0,0,1.5,""]', '[0,0,0,""]', '[0,0,37,""]', '[0,0,1,null]',
    '[0,0,1,"nan"]', '[0,0,1,"1e500"]', '[0,0,1,"4.1"]', '[0,0,1,"0.24"]', '[0,0,1,"oops"]',
])
def test_invalid_reply(bad):
    p = NS(name="Admin", unique_id=uuid4())
    with pytest.raises(ValueError):
        GiveMenu.create(p, [p], Settings(), True).selection(bad)


def test_legacy_signatures_and_new_scale_protection(game):
    p, admin, _ = game
    for kind in ("grow", "shrink", "normal"):
        sig = hmac.new(p._secret, f"ninjos-size-potions|1|{kind}".encode(), hashlib.sha256).hexdigest()
        marker = {"kind": kind, "signature": sig, "version": 1}
        assert read_marker(marker, p._secret) == Potion(kind)
        assert read_marker(dict(marker, scale="0.5"), p._secret) is None
    old = p._make_potion(Potion("grow"))
    new = p._make_potion(Potion.at(2.0))
    p._settings = Settings(growth_scale=2.75)
    assert not drink(p, admin, old).is_cancelled
    assert p._book.effects[str(admin.unique_id)].scale == 2.75
    assert p._potion_info(new)[1].size(p._settings) == 2
    tag = new.nbt[MARKER]
    tag["scale"] = StringTag("3.5")
    new.nbt[MARKER] = tag
    assert p._potion_info(new) == (True, None)
    assert drink(p, admin, new).is_cancelled
    marker = make_marker(Potion.at(1.75), p._secret)
    assert read_marker(marker, b"different key") is None
    assert read_marker(dict(marker, kind="shrink"), p._secret) is None


def test_auto_native_and_opt_out_on_reload(game, tmp_path):
    p, admin, _ = game
    backend = Mock()
    NativeBackend.discover.side_effect = None
    NativeBackend.discover.return_value = backend
    (tmp_path / "config.toml").write_text("shrink_scale = 0.4\n", encoding="utf-8")
    command(p, admin, "reload")
    assert p._collisions.enabled and p._collisions.backend is backend
    (tmp_path / "config.toml").write_text("native_collision = false\n", encoding="utf-8")
    command(p, admin, "reload")
    assert not p._collisions.enabled
    with pytest.raises(ValueError):
        Settings.from_mapping({"native_collision": 1})


def test_supported_client_and_optional_countdown(game):
    p, admin, guest = game
    p._settings = Settings(show_action_bar=True)
    guest.game_version = "26.60"
    p._register_player(guest)
    assert drink(p, guest, p._make_potion(Potion.at(2))).is_cancelled
    p._apply(admin, 1.5, 180, "command")
    for _ in range(20):
        p._tick()
    admin.send_tip.assert_called_once()
    assert "1.5x" in admin.send_tip.call_args.args[0]
    guest.send_packet.assert_not_called()
    assert p._stats["send_errors"] == 0


@pytest.mark.parametrize("kind,scale", [("shrink", 0.5), ("grow", 2), ("1.75", 1.75), ("normal", 1)])
def test_admin_drops_bottle_for_player_without_permissions(game, kind, scale):
    p, admin, guest = game
    guest.has_permission.side_effect = lambda key: False
    command(p, admin, "give", kind)
    guest.inventory.append(admin.inventory.pop())
    if scale == 1:
        p._apply(guest, 0.5, 60, "command")
    assert not drink(p, guest, guest.inventory[0]).is_cancelled
    if scale == 1:
        assert not p._book.effects
    else:
        assert p._book.effects[str(guest.unique_id)].scale == scale
    assert str(admin.unique_id) not in p._book.effects
    command(p, guest, "give", "grow")
    assert len(guest.inventory) == 1
    guest.send_form.assert_not_called()


def test_transferred_legacy_bottle_and_tampered_bottle(game):
    p, _, guest = game
    guest.has_permission.side_effect = lambda key: False
    item = p._make_potion(Potion("shrink"))
    tag = item.nbt[MARKER]
    tag["kind"] = StringTag("grow")
    item.nbt[MARKER] = tag
    assert drink(p, guest, item).is_cancelled
    assert not p._book.effects
    assert not drink(p, guest, p._make_potion(Potion("shrink"))).is_cancelled
    assert p._book.effects[str(guest.unique_id)].scale == 0.5


def test_disallowed_and_cancelled_drinks(game):
    p, _, guest = game
    p._settings = Settings(require_use_permission=True)
    item = p._make_potion(Potion.at(0.5))
    guest.has_permission.side_effect = lambda key: False
    assert drink(p, guest, item).is_cancelled
    guest.has_permission.side_effect = lambda key: True
    p.on_consume_finished(NS(item=item, player=guest, is_cancelled=True))
    p._tick()
    assert not p._book.effects
    assert not drink(p, guest, Item()).is_cancelled
    assert not p._book.effects


def test_existing_config_shares_bottles_and_restrictions_are_opt_in(game, tmp_path):
    p, admin, guest = game
    guest.has_permission.side_effect = lambda key: False
    config = tmp_path / "config.toml"
    config.write_text("growth_scale = 2.0\n", encoding="utf-8")
    command(p, admin, "reload")
    command(p, admin, 'give grow "Name With Spaces"')
    bottle = guest.inventory[0]
    assert not drink(p, guest, bottle).is_cancelled
    guest.has_permission.assert_not_called()
    config.write_text("require_use_permission = true\n", encoding="utf-8")
    command(p, admin, "reload")
    assert drink(p, guest, bottle).is_cancelled
    assert "permission to drink" in guest.send_message.call_args.args[0]
    p.on_consume_finished(NS(item=bottle, player=guest, is_cancelled=False))
    p._tick()
    assert not p._book.effects
    guest.has_permission.side_effect = lambda key: key == plugin.USE
    assert not drink(p, guest, bottle).is_cancelled
    assert p._book.effects[str(guest.unique_id)].scale == 2
    with pytest.raises(ValueError, match="require_use_permission"):
        Settings.from_mapping({"require_use_permission": "false"})
