"""Endstone adapter for NinjOS Size Potions.

Do not enable postponed annotations here: Endstone 0.11.x inspects concrete
handler annotations when registering listeners. Game/inventory writes and
packet sends run on the server thread, never recursively from packet events.
"""
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
import json
import shlex
import sys
import threading
import time
import traceback

from endstone import Player
from endstone.command import Command, CommandSender
from endstone.event import (
    EventPriority, PacketSendEvent, PlayerDeathEvent, PlayerDimensionChangeEvent,
    PlayerItemConsumeEvent, PlayerJoinEvent, PlayerQuitEvent, PlayerRespawnEvent,
    event_handler,
)
from endstone.inventory import ItemStack
from endstone.nbt import CompoundTag, IntTag, StringTag
from endstone.plugin import Plugin

from . import __version__
from .protocol import (
    ADD_PLAYER, REMOVE_ACTOR, SET_ACTOR_DATA, SUPPORTED_PROTOCOL_DESCRIPTION, ProtocolError,
    actor_data_runtime_id, add_player_runtime_id, encode_scale,
    remove_actor_unique_id, resolve_wire_protocol, rewrite_scale, encode_size, rewrite_size, pose_metadata_conflicts,
)
from .settings import EffectBook, Settings
from .collisions import Collisions
from .native_backend import COMPANION_ABI, NativeError
from .menu import GiveMenu
from .poses import native_pose
from .compatibility import client_matches_protocol, client_version_description
from .tokens import KINDS, MARKER, Potion, load_or_create_secret, make_marker, read_marker

PREFIX = "§8[§bSize Potions§8] §r"
ADMIN = "ninjos.sizepotions.admin"
USE = "ninjos.sizepotions.use"
POTION_NAMES = {
    "shrink": "§r§bPotion of Shrinking",
    "grow": "§r§6Potion of Growth",
    "normal": "§r§aPotion of Normal Size",
}


@dataclass(frozen=True)
class Snapshot:
    uid: str
    runtime_id: int
    actor_id: int
    dimension: str
    name: str
    game_version: str
    native_client: bool


def native_client_version(version: str, protocol: int = 2169) -> bool:
    """Check the recipient against the active server's closed protocol family."""
    return client_matches_protocol(version, protocol)


def item_type_name(item: ItemStack) -> str:
    return str(item.type.id)


def command_tokens(args: list[str]) -> list[str]:
    # Our one optional message parameter normally arrives as a single string.
    if len(args) == 1:
        return shlex.split(args[0], posix=True)
    return list(args)


class SizePotionsPlugin(Plugin):
    version = __version__
    api_version = "0.11"
    description = "Give shrinking, growth and reset potions with player collision scaling."
    authors = ["TheN1NJ4LL0"]
    prefix = "NinjOSSizePotions"
    commands = {
        "sizepotions": {
            "description": "Choose a size potion or check your current size.",
            "aliases": ["sp"],
            "usages": ["/sizepotions [arguments: message]"],
            "permissions": ["ninjos.sizepotions.command"],
        },
        "playersize": {
            "description": "Set, check or reset player size.",
            "usages": ["/playersize [arguments: message]"],
            "permissions": [ADMIN],
        },
    }
    permissions = {
        "ninjos.sizepotions.command": {"description": "Read help and own size status.", "default": True},
        USE: {"description": "Drink signed potions when require_use_permission is enabled.", "default": True},
        ADMIN: {"description": "Give potions, set/reset sizes, reload and diagnose.", "default": "op"},
    }

    def on_enable(self) -> None:
        self._lock = threading.RLock()
        self._settings = Settings()
        self._book = EffectBook()
        self._collisions = Collisions(self.server)
        self._collision_dimensions = {}
        self._collision_pose_flags = {}
        self._collision_notice_tick = {}
        self._collision_retry_tick = {}
        self._runtime_errors = {}
        self._secret = None
        self._ready = False
        self._server_protocol = None
        self._wire_protocol = None
        self._fault = "Initialization did not complete."
        self._running = True
        self._ticks = 0
        self._task = None
        self._players = {}  # Main-thread-only live Endstone wrappers.
        self._snapshots = {}  # Immutable values also read by packet callbacks.
        self._actor_to_runtime = {}
        self._desired = {}
        self._last_wire_tick = {}
        self._pending = {}  # (viewer UUID, target runtime ID) -> earliest server tick.
        self._reset_until = {}
        self._consumptions = []  # due tick, player UUID, runtime ID, verified potion.
        self._resync_at = set()
        self._touched = set()
        self._warnings = []
        self._stats = {"sent": 0, "rewritten": 0, "parse_errors": 0, "send_errors": 0,
                       "foreign_client_packets_skipped": 0, "runtime_errors": 0, "pose_packet_deferrals": 0}
        self.register_events(self)
        try:
            self._read_configuration()
            self._secret = load_or_create_secret(Path(self.data_folder) / "potion-key.txt")
            self._check_server_protocol()
        except Exception as exc:
            self._fault = str(exc)
            self.logger.error(f"Size potions are blocked: {exc}")
        self._sync_players()
        self._task = self.server.scheduler.run_task(self, self._tick, delay=1, period=1)
        self.logger.info(f"NinjOS Size Potions {__version__}; data folder: {self.data_folder}")
        if self._ready:
            self._configure_collisions()
            self.logger.info(
                f"Size potions ready for protocol {self._server_protocol}. Use /sp to give potions."
            )

    def _configure_collisions(self) -> None:
        # Only called at startup or after all tracked bodies have been restored.
        self._collisions.enabled = False
        if not self._settings.native_collision:
            self.logger.info("Visual sizing only (native_collision is false).")
            return
        try:
            self._collisions.turn_on()
        except (NativeError, OSError) as exc:
            self.logger.warning(f"Using visual sizing only. Native collision unavailable: {exc}")
        else:
            self.logger.info("Native collision scaling enabled.")

    def _check_server_protocol(self) -> None:
        self._ready = False
        self._server_protocol = self.server.protocol_version
        self._wire_protocol = None
        try:
            self._wire_protocol = resolve_wire_protocol(self._server_protocol)
        except ProtocolError as exc:
            self._fault = str(exc)
            raise
        self._ready = True
        self._fault = ""

    def _read_configuration(self) -> None:
        folder = Path(self.data_folder)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "config.toml"
        if not path.exists():
            default = resources.files("endstone_size_potions").joinpath("config.toml").read_text(encoding="utf-8")
            path.write_text(default, encoding="utf-8")
        # Parsing a candidate first makes reload transactional.
        document = self.reload_config()
        # tomlkit scalar wrappers are subclasses, not exact built-in int/bool.
        # Unwrap before strict validation instead of rejecting the default config.
        values = document.unwrap() if hasattr(document, "unwrap") else dict(document)
        candidate = Settings.from_mapping(values)
        self._settings = candidate

    def _snapshot(self, player: Player) -> Snapshot:
        uid = str(player.unique_id)
        version = player.game_version
        return Snapshot(uid, int(player.runtime_id), int(player.id), str(player.dimension.name),
                        player.name, version, native_client_version(version, self._server_protocol))

    def _register_player(self, player: Player) -> None:
        snap = self._snapshot(player)
        self._players[snap.uid] = player
        with self._lock:
            old = self._snapshots.get(snap.uid)
            if old and old.runtime_id != snap.runtime_id:
                self._desired.pop(old.runtime_id, None)
                self._collision_dimensions.pop(old.runtime_id, None)
                self._collision_pose_flags.pop(old.runtime_id, None)
                self._reset_until.pop(old.runtime_id, None)
                self._last_wire_tick.pop(old.runtime_id, None)
                self._actor_to_runtime.pop(old.actor_id, None)
                self._pending = {k: v for k, v in self._pending.items() if k[1] != old.runtime_id}
            self._snapshots[snap.uid] = snap
            self._actor_to_runtime[snap.actor_id] = snap.runtime_id
            effect = self._book.effects.get(snap.uid)
            if effect and snap.native_client and not effect.expired(time.monotonic()):
                self._desired[snap.runtime_id] = effect.scale
            elif old and old.runtime_id != snap.runtime_id and snap.uid in self._touched:
                # A respawn event may precede the actual runtime-ID change.
                # Carry a pending normal-size reset to the replacement actor.
                self._desired[snap.runtime_id] = 1.0
                self._reset_until[snap.runtime_id] = self._ticks + self._settings.reset_retries_ticks
            changed = old is not None and old.runtime_id != snap.runtime_id
        if changed:
            self._collision_retry_tick.pop(snap.uid, None)
            self._queue_target(snap.runtime_id)

    def _sync_players(self) -> None:
        online = {}
        for player in self.server.online_players:
            try:
                self._register_player(player)
                online[str(player.unique_id)] = player
            except Exception as exc:
                self._warn(f"Could not refresh a player snapshot: {exc}")
        stale = set(self._players) - set(online)
        for uid in stale:
            self._forget_player(uid)
        self._players = online

    def _forget_player(self, uid: str) -> None:
        self._collisions.forget(uid)
        self._collision_notice_tick.pop(uid, None)
        self._collision_retry_tick.pop(uid, None)
        self._players.pop(uid, None)
        self._consumptions = [x for x in self._consumptions if x[1] != uid]
        self._book.cooldowns.pop(uid, None)
        if self._settings.reset_on_quit:
            self._book.clear(uid)
        self._touched.discard(uid)
        with self._lock:
            snap = self._snapshots.pop(uid, None)
            rid = snap.runtime_id if snap else None
            if snap:
                self._collisions.retired_dimensions.pop(rid, None)
                self._actor_to_runtime.pop(snap.actor_id, None)
                self._desired.pop(rid, None)
                self._collision_dimensions.pop(rid, None)
                self._collision_pose_flags.pop(rid, None)
                self._reset_until.pop(rid, None)
                self._last_wire_tick.pop(rid, None)
            self._pending = {k: v for k, v in self._pending.items() if k[0] != uid and k[1] != rid}

    def _warn(self, message: str) -> None:
        with self._lock:
            if len(self._warnings) < 5 and message not in self._warnings:
                self._warnings.append(message)

    def _report_runtime_error(self, scope: str, exc: Exception) -> None:
        """Keep counts/details without printing the same traceback every tick.

        The first failure is logged immediately. Repeats for a scope produce at
        most one summary per 100 server ticks. Nothing is treated as a success.
        """
        self._stats["runtime_errors"] += 1
        entry = self._runtime_errors.get(scope)
        if entry is None:
            if len(self._runtime_errors) >= 128:
                self._runtime_errors.pop(next(iter(self._runtime_errors)))
            entry = {"count": 0, "suppressed": 0, "first_tick": self._ticks,
                     "last_logged_tick": self._ticks - 100}
            self._runtime_errors[scope] = entry
        entry["count"] += 1
        entry["last_tick"] = self._ticks
        entry["last_error"] = f"{type(exc).__name__}: {exc}"[:2000]
        if self._ticks - entry["last_logged_tick"] < 100:
            entry["suppressed"] += 1
            return
        entry["last_logged_tick"] = self._ticks
        summary = f"Size potions {scope}: {entry['last_error']}"
        if entry["count"] == 1:
            summary += "\n" + "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        else:
            summary += f" (occurrences={entry['count']}; suppressed={entry['suppressed']})"
        self.logger.error(summary)

    def _queue_pair(self, viewer_uid: str, rid: int, delay: int = 1) -> None:
        with self._lock:
            if len(self._pending) >= 4096 and (viewer_uid, rid) not in self._pending:
                return  # The periodic refresh will retry without an unbounded queue.
            key = (viewer_uid, rid)
            due = self._ticks + max(1, delay)
            self._pending[key] = min(self._pending.get(key, due), due)

    def _queue_target(self, rid: int, delay: int = 1) -> None:
        with self._lock:
            uids = tuple(self._snapshots)
        for uid in uids:
            self._queue_pair(uid, rid, delay)

    def _tick(self) -> None:
        if not self._running:
            return
        self._ticks += 1
        try:
            if self._ticks % 20 == 0 or self._ticks in self._resync_at:
                self._resync_at.discard(self._ticks)
                self._sync_players()
            due_consumptions = [x for x in self._consumptions if x[0] <= self._ticks]
            self._consumptions = [x for x in self._consumptions if x[0] > self._ticks]
            for _, uid, rid, potion in due_consumptions:
                player = self._players.get(uid)
                if player is None or int(player.runtime_id) != rid or not self._ready:
                    continue
                if potion.kind == "normal":
                    self._reset(uid, "Normal size restored.")
                else:
                    try:
                        self._apply(player, potion.size(self._settings), self._settings.duration_seconds, potion.kind)
                        self._book.cooldowns[uid] = time.monotonic() + self._settings.cooldown_seconds
                    except (ValueError, OSError) as exc:
                        player.send_message(PREFIX + "§cConsumed potion could not apply: " + str(exc))
                        self._warn(f"Potion application failed for {player.name}: {exc}")
            self._collision_tick()
            if self._ticks % 20 == 0:
                now = time.monotonic()
                for uid in self._book.expired_ids(now):
                    self._reset(uid, "Your size potion has worn off.")
                self._book.cooldowns = {k: v for k, v in self._book.cooldowns.items() if v > now}
                if self._settings.show_action_bar:
                    for uid, effect in tuple(self._book.effects.items()):
                        player = self._players.get(uid)
                        if player:
                            left = effect.remaining(now)
                            duration = "until reset" if left is None else f"{left}s"
                            player.send_tip(f"§bSize: {effect.scale:g}x §7| {duration}")
                with self._lock:
                    warnings, self._warnings = self._warnings, []
                for message in warnings:
                    self.logger.warning(message)
            with self._lock:
                for rid, deadline in tuple(self._reset_until.items()):
                    if self._ticks >= deadline:
                        self._reset_until.pop(rid, None)
                        if self._desired.get(rid) == 1.0:
                            self._desired.pop(rid, None)
                            self._collision_dimensions.pop(rid, None)
                            self._collision_pose_flags.pop(rid, None)
                refresh_ids = tuple(self._desired) if self._ticks % self._settings.refresh_ticks == 0 else ()
            for rid in refresh_ids:
                self._queue_target(rid)
            with self._lock:
                due = [key for key, tick in self._pending.items() if tick <= self._ticks]
                for key in due:
                    self._pending.pop(key, None)
            for viewer_uid, rid in due:
                self._send_scale(viewer_uid, rid)
        except Exception as exc:
            self._report_runtime_error("tick", exc)

    def _send_scale(self, viewer_uid: str, rid: int) -> bool:
        if not self._ready:
            return False
        with self._lock:
            scale = self._desired.get(rid)
            viewer_snap = self._snapshots.get(viewer_uid)
            target_snap = next((s for s in self._snapshots.values() if s.runtime_id == rid), None)
            tick = self._last_wire_tick.get(rid, 0)
            dimensions = self._collision_dimensions.get(rid)
        if scale is None or viewer_snap is None or target_snap is None:
            return False
        if not viewer_snap.native_client or not target_snap.native_client:
            return False
        if viewer_snap.dimension != target_snap.dimension:
            return False
        viewer = self._players.get(viewer_uid)
        target = self._players.get(target_snap.uid)
        if viewer is None or target is None:
            return False
        try:
            if not viewer.is_valid or not target.is_valid:
                return False
            # Also check live values during respawn/dimension changes.
            if str(viewer.dimension.name) != str(target.dimension.name) or int(target.runtime_id) != rid:
                return False
            # 0.11.18 has no Player.can_see binding. Respect it on builds
            # that expose it, and otherwise send only the metadata delta.
            can_see = getattr(viewer, "can_see", None)
            if viewer_uid != target_snap.uid and can_see is not None and not can_see(target):
                return False
            # Scale metadata does not spawn an actor or reveal a hidden player.
            viewer.send_packet(
                SET_ACTOR_DATA,
                (encode_scale(rid, scale, tick, protocol_version=self._server_protocol) if dimensions is None else
                 encode_size(rid, scale, tick, dimensions=dimensions, protocol_version=self._server_protocol)),
            )
            with self._lock:
                self._stats["sent"] += 1
            return True
        except Exception as exc:
            with self._lock:
                self._stats["send_errors"] += 1
            self._warn(f"Could not send visual scale update: {exc}")
            return False

    @event_handler(priority=EventPriority.HIGHEST, ignore_cancelled=True)
    def on_packet_send(self, event: PacketSendEvent) -> None:
        packet_id = event.packet_id
        if not self._ready or packet_id not in (ADD_PLAYER, SET_ACTOR_DATA, REMOVE_ACTOR):
            return
        # No world/inventory writes or packet sends occur in this callback.
        # An event may be pre-login; never assume a Player exists.
        player = event.player
        if player is None:
            return
        viewer_uid = str(player.unique_id)
        with self._lock:
            snap = self._snapshots.get(viewer_uid)
            if snap is None:
                return
            if not snap.native_client:
                self._stats["foreign_client_packets_skipped"] += 1
                return
        try:
            payload = event.payload
            if packet_id == ADD_PLAYER:
                rid = add_player_runtime_id(payload)
                with self._lock:
                    managed = rid in self._desired
                if managed:
                    # Follow the original spawn next tick; never replace it with
                    # a partial packet or try to guess the held-item schema.
                    self._queue_pair(viewer_uid, rid)
                return
            if packet_id == REMOVE_ACTOR:
                unique_id = remove_actor_unique_id(payload)
                with self._lock:
                    rid = self._actor_to_runtime.get(unique_id)
                    self._pending.pop((viewer_uid, rid), None)
                return
            rid = actor_data_runtime_id(payload)
            with self._lock:
                desired = self._desired.get(rid)
                dimensions = self._collision_dimensions.get(rid)
                flags = self._collision_pose_flags.get(rid)
            if desired is None:
                return
            if dimensions is not None and flags is not None and pose_metadata_conflicts(
                    payload, flags, protocol_version=self._server_protocol):
                # No native calls in this callback. Stop writing the previous
                # standing box into a new crawl/sneak metadata update.
                dimensions = None
                with self._lock:
                    self._collision_dimensions.pop(rid, None)
                    self._collision_pose_flags.pop(rid, None)
                    self._stats["pose_packet_deferrals"] += 1
                self._queue_target(rid, delay=2)
            if dimensions is None:
                rewritten, decoded = rewrite_scale(payload, desired, protocol_version=self._server_protocol)
            else:
                rewritten, decoded = rewrite_size(
                    payload, desired, dimensions=dimensions, protocol_version=self._server_protocol,
                )
            with self._lock:
                self._last_wire_tick[rid] = max(self._last_wire_tick.get(rid, 0), decoded.tick)
            if rewritten != payload:
                event.payload = rewritten
                with self._lock:
                    self._stats["rewritten"] += 1
        except ProtocolError as exc:
            # Fail open for the original server packet. Never destroy unrelated
            # metadata and never fabricate a parser offset after an error.
            with self._lock:
                self._stats["parse_errors"] += 1
            self._warn(f"Left packet {packet_id} unchanged: {exc}. Check /sizepotions doctor.")
        except Exception as exc:
            with self._lock:
                self._stats["parse_errors"] += 1
            self._warn(f"Packet callback left packet {packet_id} unchanged: {exc}")

    def _potion_info(self, item: ItemStack) -> tuple[bool, Potion | None]:
        if item_type_name(item) != "minecraft:potion":
            return False, None
        data = item.nbt.to_dict()
        if MARKER not in data:
            return False, None
        if self._secret is None or item.data != 0:
            return True, None
        return True, read_marker(data[MARKER], self._secret)

    def _can_drink(self, player: Player) -> bool:
        # Signed bottles can be traded. Giving them still requires ADMIN.
        return not self._settings.require_use_permission or player.has_permission(USE)

    @event_handler(priority=EventPriority.HIGHEST, ignore_cancelled=True)
    def on_consume_check(self, event: PlayerItemConsumeEvent) -> None:
        item = event.item
        try:
            marked, potion = self._potion_info(item)
        except Exception as exc:
            self._warn(f"Could not inspect potion data: {exc}")
            return
        if not marked:
            return
        reason = None
        player = event.player
        uid = str(player.unique_id)
        if not self._ready:
            reason = "Size potions are disabled on this server. Your potion was not used."
        elif potion is None:
            reason = "This size potion has an invalid signature or was modified."
        elif not native_client_version(player.game_version, self._server_protocol):
            reason = (f"This server requires a native {client_version_description(self._server_protocol)} "
                      "client; your potion was not used.")
        elif not self._can_drink(player):
            reason = "You do not have permission to drink size potions."
        elif potion.kind != "normal" and self._book.cooldown_remaining(uid, time.monotonic()):
            reason = "Wait for the size-potion cooldown. Your potion was not used."
        if reason is None and potion.kind != "normal":
            try:
                self._collisions.preflight(player, potion.size(self._settings))
            except (ValueError, OSError) as exc:
                reason = f"{exc} Your potion was not used."
        if reason:
            event.is_cancelled = True
            player.send_message(PREFIX + "§c" + reason)

    @event_handler(priority=EventPriority.MONITOR, ignore_cancelled=True)
    def on_consume_finished(self, event: PlayerItemConsumeEvent) -> None:
        if event.is_cancelled or not self._ready:
            return
        player = event.player
        uid = str(player.unique_id)
        item = event.item
        try:
            if item_type_name(item) == "minecraft:milk_bucket":
                if not self._settings.milk_resets or uid not in self._book.effects:
                    return
                potion = Potion("normal")
            else:
                marked, potion = self._potion_info(item)
                if not marked or potion is None or not self._can_drink(player):
                    return
                if not native_client_version(player.game_version, self._server_protocol):
                    return
            self._register_player(player)
            self._consumptions.append((self._ticks + 1, uid, int(player.runtime_id), potion))
            # Vanilla remains responsible for consuming exactly one potion and
            # returning its glass bottle. Do not alter event.item or the slot.
        except Exception as exc:
            self._warn(f"Could not queue a consumed size potion: {exc}")

    def _apply(self, player: Player, scale: float, seconds: int, source: str) -> None:
        if not self._ready:
            raise ValueError(self._fault or "Size potion writer is blocked.")
        if not native_client_version(player.game_version, self._server_protocol):
            raise ValueError(f"{player.name} is not using a supported native client.")
        scale = self._settings.validate_scale(scale)
        uid = str(player.unique_id)
        self._register_player(player)
        if scale == 1.0:
            self._reset(uid, "Normal size restored.", force=True)
            return
        if type(seconds) is not int or not 0 <= seconds <= 86400:
            raise ValueError("Duration must be 0 to 86400 seconds.")
        self._collisions.apply(player, scale)
        self._collision_retry_tick.pop(uid, None)
        state = self._collisions.states.get(uid)
        if state:
            with self._lock:
                self._collision_dimensions[state.runtime_id] = state.network_dimensions
                self._collision_pose_flags[state.runtime_id] = self._native_flags(state.last_shape)
        effect = self._book.apply(uid, scale, seconds, source, time.monotonic())
        self._touched.add(uid)
        rid = int(player.runtime_id)
        with self._lock:
            self._desired[rid] = scale
            self._reset_until.pop(rid, None)
        self._queue_target(rid)
        left = effect.remaining(time.monotonic())
        duration = "until reset" if left is None else f"for {left} seconds"
        if state:
            player.send_message(PREFIX + f"§aSize set to §f{scale:g}x §a{duration}.")
        else:
            player.send_message(PREFIX + f"§aVisual size set to §f{scale:g}x §a{duration}. §7Collision and reach are unchanged.")

    def _reset(self, uid: str, message: str = "", force: bool = False) -> bool:
        player = self._players.get(uid)
        if player and uid in self._collisions.states:
            # Explicit admin reset may retry immediately, but never bypasses
            # native clearance. Scheduled failures back off for 100 ticks.
            if not force and self._ticks < self._collision_retry_tick.get(uid, 0):
                return False
            try:
                if not self._collisions.reset(player):
                    with self._lock:
                        self._collision_dimensions.pop(int(player.runtime_id), None)
                        self._collision_pose_flags.pop(int(player.runtime_id), None)
                    if self._ticks >= self._collision_notice_tick.get(uid, 0):
                        player.send_message(PREFIX + "§eNormal size is waiting for clear space. Walk out, or ask an admin to use /sizepotions rescue.")
                        self._collision_notice_tick[uid] = self._ticks + 100
                    return False
                self._drain_collision_resets()
                self._collision_retry_tick.pop(uid, None)
            except Exception as exc:
                # Keep the physical baseline and visual effect until recovery
                # really succeeds. A clearance error must not erase either.
                state = self._collisions.states.get(uid)
                if state:
                    self._collisions.request_reset(uid, "Native reset failed; recovery remains pending.", state.last_observed)
                    state.last_error = f"{type(exc).__name__}: {exc}"
                with self._lock:
                    self._collision_dimensions.pop(int(player.runtime_id), None)
                    self._collision_pose_flags.pop(int(player.runtime_id), None)
                self._collision_retry_tick[uid] = self._ticks + 100
                self._report_runtime_error(f"native reset for {player.name}", exc)
                if self._ticks >= self._collision_notice_tick.get(uid, 0):
                    player.send_message(PREFIX + "§cSize reset is pending. Move to clear space or ask an admin for /sp rescue.")
                    self._collision_notice_tick[uid] = self._ticks + 100
                return False
        self._collision_retry_tick.pop(uid, None)
        old = self._book.clear(uid)
        self._consumptions = [x for x in self._consumptions if x[1] != uid]
        self._book.cooldowns.pop(uid, None)
        player = self._players.get(uid)
        with self._lock:
            snap = self._snapshots.get(uid)
        if snap and (old is not None or force or uid in self._touched):
            with self._lock:
                self._desired[snap.runtime_id] = 1.0
                self._reset_until[snap.runtime_id] = self._ticks + self._settings.reset_retries_ticks
            if snap.runtime_id in self._collision_dimensions:
                with self._lock:
                    viewers = tuple(self._snapshots)
                for viewer_uid in viewers:
                    self._send_scale(viewer_uid, snap.runtime_id)
                with self._lock:
                    self._collision_dimensions.pop(snap.runtime_id, None)
                    self._collision_pose_flags.pop(snap.runtime_id, None)
            self._queue_target(snap.runtime_id)
            self._touched.add(uid)
        if player and message:
            player.send_message(PREFIX + "§a" + message)
        return True

    @event_handler
    def on_player_join(self, event: PlayerJoinEvent) -> None:
        self._register_player(event.player)
        uid = str(event.player.unique_id)
        effect = self._book.effects.get(uid)
        if effect and effect.expired(time.monotonic()):
            self._book.clear(uid)
        elif effect:
            self._touched.add(uid)
            self._queue_target(int(event.player.runtime_id), delay=10)
        self._resync_at.add(self._ticks + 10)
        with self._lock:
            rids = tuple(self._desired)
        for rid in rids:
            self._queue_pair(uid, rid, delay=10)

    @event_handler
    def on_player_quit(self, event: PlayerQuitEvent) -> None:
        try:
            self._collisions.reset(event.player, force=True)
        except (ValueError, OSError) as exc:
            self._warn(f"Disconnect native reset could not be verified: {exc}")
        self._forget_player(str(event.player.unique_id))

    @event_handler
    def on_player_death(self, event: PlayerDeathEvent) -> None:
        uid = str(event.player.unique_id)
        self._consumptions = [x for x in self._consumptions if x[1] != uid]
        if uid in self._collisions.states:
            try:
                self._collisions.reset(event.player, force=True)
                self._drain_collision_resets()
            except (ValueError, OSError) as exc:
                self._warn(f"Death native reset could not be verified: {exc}")
                self._collisions.forget(uid)
            self._reset(uid)
        elif self._settings.reset_on_death:
            self._reset(uid)

    @event_handler
    def on_player_respawn(self, event: PlayerRespawnEvent) -> None:
        uid = str(event.player.unique_id)
        self._register_player(event.player)
        if uid in self._touched and uid not in self._book.effects:
            self._reset(uid, force=True)
        self._resync_at.update((self._ticks + 2, self._ticks + 10))
        self._queue_target(int(event.player.runtime_id), delay=10)

    @event_handler
    def on_player_dimension_change(self, event: PlayerDimensionChangeEvent) -> None:
        uid = str(event.player.unique_id)
        self._register_player(event.player)
        with self._lock:
            self._pending = {k: v for k, v in self._pending.items() if k[0] != uid}
            rids = tuple(self._desired)
        self._resync_at.update((self._ticks + 2, self._ticks + 10))
        for rid in rids:
            self._queue_pair(uid, rid, delay=10)
        self._queue_target(int(event.player.runtime_id), delay=10)

    def _make_potion(self, potion: Potion) -> ItemStack:
        if self._secret is None:
            raise ValueError("Potion signing is unavailable.")
        token = make_marker(potion, self._secret)
        size = potion.size(self._settings)
        item = ItemStack("minecraft:potion", 1, 0)  # Water: no extra vanilla effects.
        meta = item.item_meta
        if meta is None:
            meta = self.server.item_factory.get_item_meta(item.type.id)
        if meta is None:
            raise RuntimeError("Endstone did not supply metadata for minecraft:potion")
        meta.display_name = POTION_NAMES[potion.kind] + f" §r§f({size:g}x)"
        if potion.kind == "normal":
            detail = "§r§7Restores your normal size."
        else:
            detail = f"§r§7Size {size:g}x for {self._settings.duration_seconds}s"
        meta.lore = [detail, "§r§8NinjOS Size Potions"]
        if not item.set_item_meta(meta):
            raise RuntimeError("Endstone rejected the potion display metadata")
        nbt = item.nbt
        nbt[MARKER] = CompoundTag({key: IntTag(value) if key == "version" else StringTag(value)
                                   for key, value in token.items()})
        item.nbt = nbt
        # Verify the real ItemStack round-trip before putting it in an inventory.
        if self._potion_info(item) != (True, potion):
            raise RuntimeError("Endstone did not retain the signed potion marker")
        return item

    def _give_potions(self, sender: CommandSender, targets: list[Player], potion: Potion, amount: int) -> None:
        self._require_admin(sender)
        if not self._ready:
            raise ValueError(self._fault or "Size potions are unavailable.")
        if type(amount) is not int or not 1 <= amount <= self._settings.max_give_amount:
            raise ValueError(f"Amount must be 1 to {self._settings.max_give_amount}.")
        size = potion.size(self._settings)
        if self._collisions.enabled:
            self._collisions.validate_scale(size)
        for target in targets:
            delivered = 0
            for _ in range(amount):
                if target.inventory.add_item(self._make_potion(potion)):
                    break
                delivered += 1
            suffix = " §eInventory full." if delivered < amount else ""
            sender.send_message(PREFIX + f"§aGave {target.name} {delivered}/{amount} {potion.kind} "
                                f"potion(s) at {size:g}x.{suffix}")

    def _give_menu(self, sender: CommandSender) -> None:
        self._require_admin(sender)
        if not isinstance(sender, Player):
            raise ValueError("Open /sp in game or use /sp give <size> <player> [amount].")
        if not self._ready:
            raise ValueError(self._fault)
        menu = GiveMenu.create(sender, self.server.online_players, self._settings, self._collisions.enabled)

        def submit(player: Player, reply: str) -> None:
            if not self._running or player.unique_id != menu.recipients[0][0]:
                return
            try:
                self._require_admin(player)
                uid, potion, amount = menu.selection(reply)
                # Resolve the original UUID again. Player order and names can change.
                target = self.server.get_player(uid)
                if target is None or not target.is_valid:
                    raise ValueError("That player went offline. Open /sp to pick another player.")
                self._give_potions(player, [target], potion, amount)
            except (ValueError, OSError) as exc:
                player.send_message(PREFIX + "§c" + str(exc))
            except Exception:
                self.logger.error("Size potion form error:\n" + traceback.format_exc())
                player.send_message(PREFIX + "§cCould not give potions. Check the server log.")

        sender.send_form(menu.form(submit))

    def _targets(self, sender: CommandSender, token: str | None, allow_all: bool = True) -> list[Player]:
        self._sync_players()
        if token is None or token == "@s":
            if not isinstance(sender, Player):
                raise ValueError("Specify an online player name when using the console.")
            return [sender]
        if token == "@a" and allow_all:
            players = list(self._players.values())
            if not players:
                raise ValueError("No players are online.")
            return players
        matches = [p for p in self._players.values() if p.name.casefold() == token.casefold()]
        if len(matches) != 1:
            raise ValueError("Player not found. Use an exact online name, @s, or @a; quote names with spaces.")
        return matches

    def _require_admin(self, sender: CommandSender) -> None:
        if not sender.has_permission(ADMIN):
            raise ValueError("You do not have permission to administer size potions.")

    def _help(self, sender: CommandSender) -> None:
        sender.send_message(PREFIX + "§f/sp status §7shows your current size.")
        if sender.has_permission(ADMIN):
            sender.send_message("§e/sp §7opens the size potion menu.")
            sender.send_message("§e/sp give <size|shrink|grow|normal> [player] [amount]")
            sender.send_message("§e/playersize set <scale> [seconds] [player] §7(0 seconds = until reset)")
            sender.send_message("§e/playersize reset [player] §7| §e/playersize status [player]")
            sender.send_message("§e/sizepotions doctor §7| §e/sizepotions reload")
            sender.send_message("§e/sizepotions collision <on|off> | /sizepotions inspect [player]")
            sender.send_message("§e/sizepotions rescue [player] | /sizepotions export")
            sender.send_message("§7Targets: exact quoted name, @s, or @a. Default target: yourself.")

    def _status(self, sender: CommandSender, targets: list[Player]) -> None:
        now = time.monotonic()
        for target in targets:
            uid = str(target.unique_id)
            effect = self._book.effects.get(uid)
            if uid in self._collisions.states and self._collisions.states[uid].pending_reset:
                text = f"{target.name}: native reset pending; move to clear space or use rescue."
            elif effect is None or effect.expired(now):
                text = f"{target.name}: normal size (1x)."
            else:
                left = effect.remaining(now)
                duration = "until reset" if left is None else f"{left}s remaining"
                text = f"{target.name}: {effect.scale:g}x, {duration}, source={effect.source}."
            sender.send_message(PREFIX + text)

    def _doctor(self, sender: CommandSender) -> None:
        self._sync_players()
        state = "writer ready" if self._ready else "BLOCKED: " + self._fault
        sender.send_message(PREFIX + f"§f{__version__} | {state}")
        sender.send_message(f"§7Server: {self.server.version}; BDS: {self.server.minecraft_version}; protocol: {self.server.protocol_version}")
        sender.send_message(f"§7Supported protocols: {SUPPORTED_PROTOCOL_DESCRIPTION}; selected wire format: {self._wire_protocol}")
        sender.send_message(f"§7Data folder: {self.data_folder}")
        access = USE if self._settings.require_use_permission else "any player with a signed bottle"
        sender.send_message(f"§7Drinking access: {access}")
        with self._lock:
            stats = dict(self._stats)
            snapshots = tuple(self._snapshots.values())
            active, pending = len(self._book.effects), len(self._pending)
        sender.send_message(f"§7Active effects: {active}; queued updates: {pending}; sent: {stats['sent']}; rewritten: {stats['rewritten']}")
        sender.send_message(f"§7Parse errors: {stats['parse_errors']}; send errors: {stats['send_errors']}; foreign-client packets skipped: {stats['foreign_client_packets_skipped']}")
        for snap in snapshots:
            status = "native format allowed" if snap.native_client else "BLOCKED CLIENT VERSION"
            sender.send_message(f"§7{snap.name}: client {snap.game_version}, runtime {snap.runtime_id}, {status}")
        status = "ON" if self._collisions.enabled else "OFF"
        backend = "bound" if self._collisions.backend else self._collisions.fault
        sender.send_message(f"§7Native collision: {status}; backend: {backend}; tracked: {len(self._collisions.states)}")
        if self._collisions.backend:
            details = self._collisions.backend.details
            sender.send_message(f"§7Native profile: {details.get('profile')}; named functions: {details.get('symbols_resolved')}; runtime SHA256: {details.get('runtime_sha256')}")
        sender.send_message(f"§7Clearance: Dimension.loaded_chunks; runtime error count: {self._stats['runtime_errors']}")
        sender.send_message(f"§7Pose packet deferrals: {self._stats['pose_packet_deferrals']}; companion ABI: {COMPANION_ABI}")
        sender.send_message("§7Supported poses: standing, sneaking and crawling on dry land.")

    def on_command(self, sender: CommandSender, command: Command, args: list[str]) -> bool:
        try:
            words = command_tokens(args)
            if (not words and command.name != "playersize" and isinstance(sender, Player)
                    and sender.has_permission(ADMIN)):
                self._give_menu(sender)
                return True
            if not words or words[0].lower() == "help":
                self._help(sender)
                return True
            action = words[0].lower()
            if command.name in ("sizepotions", "sp") and action in ("collision", "inspect", "rescue", "export"):
                self._collision_command(sender, words)
                return True
            if command.name == "playersize":
                self._require_admin(sender)
                if action == "set" and 2 <= len(words) <= 4:
                    scale = self._settings.validate_scale(float(words[1]))
                    seconds = int(words[2]) if len(words) >= 3 else self._settings.duration_seconds
                    if not 0 <= seconds <= 86400:
                        raise ValueError("Duration must be 0 to 86400 seconds.")
                    targets = self._targets(sender, words[3] if len(words) == 4 else None)
                    if not self._ready:
                        raise ValueError(self._fault)
                    # Validate the entire target set before applying any effect.
                    if any(not native_client_version(p.game_version, self._server_protocol) for p in targets):
                        raise ValueError("One or more targets have an unsupported client version; nobody was changed.")
                    if self._collisions.enabled and scale != 1:
                        for target in targets:
                            self._collisions.preflight(target, scale)
                    for target in targets:
                        self._apply(target, scale, seconds, "command")
                    sender.send_message(PREFIX + f"§aRequested {scale:g}x for {len(targets)} player(s).")
                elif action in ("reset", "status") and len(words) <= 2:
                    targets = self._targets(sender, words[1] if len(words) == 2 else None)
                    if action == "status":
                        self._status(sender, targets)
                    else:
                        for target in targets:
                            self._reset(str(target.unique_id), "Normal size restored.", force=True)
                        sender.send_message(PREFIX + f"§aReset requested for {len(targets)} player(s).")
                else:
                    self._help(sender)
                return True
            if action == "status" and len(words) == 1:
                self._status(sender, self._targets(sender, None))
                return True
            self._require_admin(sender)
            if action in ("menu", "give") and len(words) == 1:
                self._give_menu(sender)
            elif action == "give" and 2 <= len(words) <= 4:
                kind = {"growth": "grow", "reset": "normal"}.get(words[1].lower(), words[1].lower())
                if kind in KINDS:
                    size = Potion(kind).size(self._settings)
                else:
                    try:
                        size = float(kind.removesuffix("x"))
                    except ValueError:
                        raise ValueError("Choose shrink, grow, normal or a size such as 0.75.") from None
                potion = Potion.at(self._settings.validate_scale(size))
                amount = int(words[3]) if len(words) == 4 else 1
                targets = self._targets(sender, words[2] if len(words) >= 3 else None)
                self._give_potions(sender, targets, potion, amount)
            elif action == "doctor" and len(words) == 1:
                self._doctor(sender)
            elif action == "reload" and len(words) == 1:
                if self._collisions.states:
                    raise ValueError("Reset all native-size players before reloading. Use rescue for a blocked reset.")
                old_settings = self._settings
                try:
                    self._read_configuration()
                    if self._secret is None:
                        self._secret = load_or_create_secret(Path(self.data_folder) / "potion-key.txt")
                    self._check_server_protocol()
                except Exception:
                    self._settings = old_settings
                    raise
                self._consumptions.clear()
                for uid in tuple(self._book.effects):
                    self._reset(uid, "Your size was reset because size-potion settings were reloaded.")
                self._configure_collisions()
                sender.send_message(PREFIX + "§aSettings reloaded. Active effects were reset.")
            else:
                self._help(sender)
        except (ValueError, OSError) as exc:
            sender.send_message(PREFIX + "§c" + str(exc))
        except Exception:
            self.logger.error("Size potion command error:\n" + traceback.format_exc())
            sender.send_message(PREFIX + "§cThe command failed; inspect the server log. No success is being assumed.")
        return True

    @staticmethod
    def _native_flags(shape) -> dict[str, bool]:
        return {key: getattr(shape, key) for key in
                ("riding", "sneaking", "crawling", "swimming", "gliding", "sleeping")}

    def _drain_collision_resets(self) -> None:
        with self._lock:
            for rid, dimensions in self._collisions.retired_dimensions.items():
                self._collision_dimensions[rid] = dimensions
                self._collision_pose_flags.pop(rid, None)
            self._collisions.retired_dimensions.clear()

    def _collision_tick(self) -> None:
        for uid in tuple(self._collisions.states):
            player = self._players.get(uid)
            if player is None or not player.is_valid:
                self._collisions.forget(uid)
                continue
            if self._ticks < self._collision_retry_tick.get(uid, 0):
                continue
            try:
                reason = self._collisions.maintain(player)
                state = self._collisions.states.get(uid)
                if state:
                    with self._lock:
                        old_dimensions = self._collision_dimensions.get(state.runtime_id)
                        if state.network_dimensions is None:
                            self._collision_dimensions.pop(state.runtime_id, None)
                            self._collision_pose_flags.pop(state.runtime_id, None)
                        else:
                            self._collision_dimensions[state.runtime_id] = state.network_dimensions
                            self._collision_pose_flags[state.runtime_id] = self._native_flags(state.last_shape)
                    if state.network_dimensions is not None and old_dimensions != state.network_dimensions:
                        self._queue_target(state.runtime_id)
                if reason:
                    if state and not state.pending_reset:
                        self._collisions.request_reset(uid, reason, state.last_observed)
                    # Persist pending requests, but do not lose a one-shot actor
                    # replacement reason when the state has already been retired.
                    if state is None or self._ticks % 10 == 0:
                        self._reset(uid, reason)
            except Exception as exc:
                state = self._collisions.states.get(uid)
                if state:
                    state.failures += 1
                    state.last_error = f"{type(exc).__name__}: {exc}"
                    self._collisions.request_reset(uid, "Native maintenance error; recovery remains pending.", state.last_observed)
                with self._lock:
                    self._collision_dimensions.pop(int(player.runtime_id), None)
                    self._collision_pose_flags.pop(int(player.runtime_id), None)
                self._collision_retry_tick[uid] = self._ticks + 100
                self._report_runtime_error(f"native maintenance for {player.name}", exc)
        self._drain_collision_resets()

    def _collision_command(self, sender: CommandSender, words: list[str]) -> None:
        self._require_admin(sender)
        action = words[0].lower()
        if action == "collision" and len(words) == 2:
            mode = words[1].lower()
            if mode == "on":
                if self._book.effects:
                    raise ValueError("Reset current effects before enabling collision scaling.")
                self._collisions.turn_on()
                sender.send_message(PREFIX + "§aCollision scaling ON. Stand on dry land to change size.")
            elif mode == "off":
                for uid in tuple(self._collisions.states):
                    self._reset(uid, "Normal size restored.")
                if self._collisions.states:
                    raise ValueError("Some native resets are pending. Move to clear space or use rescue, then retry collision off.")
                self._collisions.enabled = False
                sender.send_message(PREFIX + "§aNative mode OFF. New potion effects are visual-only.")
            else:
                raise ValueError("Use /sizepotions collision on or /sizepotions collision off.")
        elif action == "inspect" and len(words) <= 2:
            for player in self._targets(sender, words[1] if len(words) == 2 else None):
                shape = self._collisions.inspect(player)
                state = self._collisions.states.get(str(player.unique_id))
                sender.send_message(PREFIX + f"§f{player.name}: native stored width={shape.width:.3f}, height={shape.height:.3f}; AABB={shape.maximum[0]-shape.minimum[0]:.3f} x {shape.maximum[1]-shape.minimum[1]:.3f} x {shape.maximum[2]-shape.minimum[2]:.3f}")
                sender.send_message(f"§7Observed native pose={native_pose(shape)}; crawling={shape.crawling}; swimming={shape.swimming}; sneaking={shape.sneaking}")
                if state:
                    state.last_observed = shape
                    sender.send_message(f"§7Scale={state.scale:g}; applied pose={state.pose}; transitions={state.pose_transitions}; writes={state.writes}; baseline overwrites={state.overwrites}; pose overwrites={state.pose_overwrites}; unknown shapes={state.unrecognized_shape_changes}; pending reset={bool(state.pending_reset)}")
                    if state.pose_wait_reason:
                        sender.send_message("§ePose sampling: " + state.pose_wait_reason)
                    if state.reset_trigger:
                        sender.send_message("§eReset trigger: " + state.reset_trigger)
                    if state.pending_reset:
                        sender.send_message("§eRecovery status: " + state.pending_reset)
                    if state.last_error:
                        sender.send_message("§cLast recovery error: " + state.last_error)
                self._collisions.record(str(player.unique_id), "inspect", shape)
        elif action == "rescue" and len(words) <= 2:
            for player in self._targets(sender, words[1] if len(words) == 2 else None):
                if self._collisions.rescue(player):
                    self._drain_collision_resets()
                    self._reset(str(player.unique_id), "Normal size restored at the saved starting spot.", force=True)
        elif action == "export" and len(words) == 1:
            self._sync_players()
            report = {"plugin_version": __version__, "server_version": self.server.version,
                      "minecraft_version": self.server.minecraft_version, "protocol": self.server.protocol_version,
                      "collision": self._collisions.report(), "packet_stats": dict(self._stats),
                      "python_version": sys.version.split()[0], "runtime_errors": dict(self._runtime_errors),
                      "native_collision_configured": self._settings.native_collision}
            path = Path(self.data_folder) / "collision-report.json"
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps(report, indent=2), encoding="utf-8")
            temp.replace(path)
            sender.send_message(PREFIX + f"§aReport saved: {path}")
        else:
            raise ValueError("Use collision <on|off>, inspect [player], rescue [player], or export.")

    def on_disable(self) -> None:
        if not getattr(self, "_running", False):
            return
        # Best-effort restoration while the scheduler/native server thread is live.
        for uid in tuple(self._collisions.states):
            player = self._players.get(uid)
            if player:
                try:
                    if not self._collisions.reset(player):
                        self._collisions.rescue(player)
                except Exception as exc:
                    self.logger.error(f"Native shutdown reset unverified for {player.name}: {exc}. Restart the server.")
        self._drain_collision_resets()
        self._running = False
        self._consumptions.clear()
        # Restore client models before callbacks/tasks are removed.
        with self._lock:
            for rid in tuple(self._desired):
                self._desired[rid] = 1.0
            pairs = [(uid, rid) for uid in self._snapshots for rid in self._desired]
        for uid, rid in pairs:
            self._send_scale(uid, rid)
        if self._task:
            self._task.cancel()
        self._book.effects.clear()
        self._book.cooldowns.clear()
        with self._lock:
            self._desired.clear()
            self._pending.clear()
            self._snapshots.clear()
            self._actor_to_runtime.clear()
            self._last_wire_tick.clear()
        self._collision_dimensions.clear()
        self._collision_pose_flags.clear()
        self._players.clear()
        self._ready = False
