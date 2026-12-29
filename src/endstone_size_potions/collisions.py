"""Pose-aware collision scaling with safe resets.

The native backend supplies measured dimensions. This controller never claims
that a successful write proves Bedrock client prediction honors those sizes.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from collections import deque
import math
import time
from .native_backend import COMPANION_ABI, NativeBackend, NativeError, Shape
from .poses import (SUPPORTED_POSES, POSE_SETTLE_SAMPLES, POSE_WAIT_LIMIT,
                    native_pose, close_dimensions, coherent, matches, learnable_pose)

AIR={'minecraft:air','minecraft:cave_air','minecraft:void_air'}

def proposal(shape: Shape, width: float, height: float):
    x=(shape.minimum[0]+shape.maximum[0])/2
    z=(shape.minimum[2]+shape.maximum[2])/2
    return (x-width/2,shape.minimum[1],z-width/2),(x+width/2,shape.minimum[1]+height,z+width/2)

def loaded_chunk_coordinates(dimension) -> set[tuple[int, int]]:
    """Read Endstone 0.11's real public API; never load or generate chunks.

    Endstone exposes Dimension.loaded_chunks with Chunk.x/Chunk.z.
    It does not expose Dimension.is_chunk_loaded. Unknown state is an error,
    never permission to grow. Call only on the primary server thread.
    """
    try:
        return {(chunk.x, chunk.z) for chunk in dimension.loaded_chunks}
    except Exception as exc:
        raise NativeError(
            f"Cannot verify loaded chunks through Dimension.loaded_chunks: "
            f"{type(exc).__name__}: {exc}. No clearance was authorized."
        ) from exc


def read_block_identifier(dimension, x: int, y: int, z: int) -> str:
    """Read Block.type, which is a string on the Endstone 0.11 API.

    BlockType.id is a different API. Never coerce arbitrary objects to strings
    or treat a failed read as air. The caller must check chunk availability first.
    """
    try:
        identifier = dimension.get_block_at(x, y, z).type
        if not isinstance(identifier, str):
            raise TypeError(
                "Endstone Block.type must be a string; "
                f"received {type(identifier).__name__}"
            )
        namespace, separator, name = identifier.partition(":")
        if (not separator or not namespace or not name or ":" in name
                or any(character.isspace() for character in identifier)):
            raise ValueError("Block.type did not return a namespaced block identifier")
        return identifier
    except Exception as exc:
        raise NativeError(
            f"Cannot verify clearance at ({x}, {y}, {z}): "
            f"{type(exc).__name__}: {exc}. No clearance was authorized."
        ) from exc


def verify_world_access(dimension, shape: Shape) -> None:
    """Probe a loaded block before the first native write, including shrinking.

    This checks API availability and its return type, not future clearance.
    The block need not be air for this probe; growth/reset still use clear_air.
    """
    x = math.floor((shape.minimum[0] + shape.maximum[0]) / 2)
    y = math.floor(shape.minimum[1] + min(0.05, shape.height / 2))
    z = math.floor((shape.minimum[2] + shape.maximum[2]) / 2)
    if (x // 16, z // 16) not in loaded_chunk_coordinates(dimension):
        raise NativeError("The player's current chunk is not loaded; native resizing was not authorized.")
    read_block_identifier(dimension, x, y, z)


def clear_air(dimension, minimum, maximum) -> bool:
    """Conservative air-only clearance, not precise voxel collision geometry.

    Snapshot loaded chunks once per check, not once per block. Check ALL needed
    chunks before reading ANY blocks. Missing chunks return False. API failures
    raise NativeError so callers retain recovery state and report the failure.
    """
    if len(minimum) != 3 or len(maximum) != 3:
        return False
    if not all(math.isfinite(x) for x in (*minimum, *maximum)):
        return False
    if any(hi <= lo or hi - lo > 32 for lo, hi in zip(minimum, maximum)):
        return False
    # A small inset excludes a merely touching floor or wall. Cap the inset
    # relative to the extent so even a narrow valid box samples at least a cell.
    inset = [min(0.002, (hi - lo) / 4) for lo, hi in zip(minimum, maximum)]
    low = [math.floor(x + eps) for x, eps in zip(minimum, inset)]
    high = [math.floor(x - eps) for x, eps in zip(maximum, inset)]
    if any(b < a for a, b in zip(low, high)):
        return False
    if math.prod(b - a + 1 for a, b in zip(low, high)) > 4096:
        return False
    needed = {(cx, cz)
              for cx in range(low[0] // 16, high[0] // 16 + 1)
              for cz in range(low[2] // 16, high[2] // 16 + 1)}
    if not needed.issubset(loaded_chunk_coordinates(dimension)):
        return False
    for x in range(low[0], high[0] + 1):
        for z in range(low[2], high[2] + 1):
            for y in range(low[1], high[1] + 1):
                block_id = read_block_identifier(dimension, x, y, z)
                if block_id not in AIR:
                    return False
    return True


def requires_expansion(shape: Shape, width: float, height: float) -> bool:
    """Consider actual AABB extents as well as separately stored dimensions."""
    return (width > min(shape.width, shape.maximum[0] - shape.minimum[0],
                        shape.maximum[2] - shape.minimum[2]) + 0.001
            or height > min(shape.height, shape.maximum[1] - shape.minimum[1]) + 0.001)


def unsupported_pose(player) -> str | None:
    """Public preflight hints only. Native pose flags are independently checked."""
    for attr, name in [('is_sneaking', 'sneaking'), ('is_swimming', 'swimming'),
                       ('is_gliding', 'gliding'), ('is_sleeping', 'sleeping'),
                       ('is_in_water', 'being in water'), ('is_in_lava', 'being in lava')]:
        if getattr(player, attr, False):
            return name
    return None


@dataclass
class CollisionState:
    runtime_id: int
    width: float
    height: float
    scale: float
    anchor: object
    dimension: str
    last_shape: Shape
    pending_reset: str = ''
    writes: int = 0
    overwrites: int = 0
    samples: int = 0
    failures: int = 0
    reset_trigger: str = ''
    last_error: str = ''
    last_observed: Shape | None = None
    unrecognized_shape_changes: int = 0
    pose: str = 'standing'
    pose_baselines: dict[str, tuple[float, float]] = field(default_factory=dict)
    pose_transitions: int = 0
    pose_overwrites: int = 0
    pending_pose: str = ''
    pose_wait_samples: int = 0
    calibration: tuple[float, float] | None = None
    calibration_samples: int = 0
    pose_wait_reason: str = ''
    clearance_blocks: int = 0
    network_dimensions: tuple[float, float] | None = None


class Collisions:
    def __init__(self, server):
        self.server = server
        self.backend = None
        self.enabled = False
        self.fault = 'Native probe has not run. Use /sizepotions collision on.'
        self.states: dict[str, CollisionState] = {}
        self.history = deque(maxlen=200)
        self.retired_dimensions = {}  # One-shot reset metadata, never a pose lock.
        self.last_messages = {}

    def ensure_backend(self):
        if self.backend is None:
            try:
                self.backend = NativeBackend.discover(self.server)
            except (OSError, ValueError) as exc:
                self.fault = str(exc)
                raise NativeError(self.fault) from exc
        self.fault = ''
        return self.backend

    def turn_on(self):
        self.ensure_backend()
        self.enabled = True

    def record(self, uid, action, shape=None, **extra):
        item = {'time': time.time(), 'uid': uid, 'action': action, **extra}
        if shape:
            item['native'] = shape.report()
        self.history.append(item)

    def inspect(self, player):
        return self.ensure_backend().inspect(player)

    @staticmethod
    def validate_scale(scale):
        if not math.isfinite(scale) or not 0.25 <= scale <= 4:
            raise NativeError('Collision scaling supports 0.25x to 4x.')

    def preflight(self, player, scale):
        if not self.enabled:
            return None
        self.validate_scale(scale)
        self.ensure_backend()
        uid = str(player.unique_id)
        state = self.states.get(uid)
        measured = self.backend.inspect(player)
        if state and state.runtime_id != int(player.runtime_id):
            self.forget(uid)
            state = None
        if state and state.pending_reset and scale != 1:
            raise NativeError('Finish the pending normal-size reset in clear space before applying another native size.')
        # Capture/replace potion effects while standing. Subsequent pose changes
        # are handled by maintain(), not by pretending a crawl is the baseline.
        pose = unsupported_pose(player) or native_pose(measured)
        if scale != 1 and pose != 'standing':
            raise NativeError(f'Start or replace a native size while standing, not {pose}.')
        if not coherent(measured):
            raise NativeError('Stored dimensions and actual body disagree; stand normally before resizing.')
        if state is None:
            verify_world_access(player.dimension, measured)
            if not (0.45 <= measured.width <= 0.85 and 1.6 <= measured.height <= 2.1):
                raise NativeError('Stand normally before starting: native baseline is not within the standing-player envelope.')
            width, height = measured.width, measured.height
        else:
            width, height = state.width, state.height
        dw, dh = width * scale, height * scale
        if requires_expansion(measured, dw, dh) and not clear_air(player.dimension, *proposal(measured, dw, dh)):
            raise NativeError('Not enough clear air to grow. Move away from blocks and try again.')
        return measured, width, height

    def apply(self, player, scale):
        if not self.enabled:
            return
        measured, width, height = self.preflight(player, scale)
        uid = str(player.unique_id)
        state = self.states.get(uid)
        if state is None:
            state = CollisionState(int(player.runtime_id), width, height, 1, player.location,
                                   str(player.dimension.name), measured)
            state.pose_baselines['standing'] = (width, height)
            self.states[uid] = state
        try:
            out = self.backend.resize(player, width * scale, height * scale, queue=True)
        except NativeError as exc:
            state.pending_reset = 'Native resize failed; recovery required.'
            state.network_dimensions = None
            self.record(uid, 'write_error', error=str(exc))
            raise
        state.scale = scale
        state.pending_reset = state.reset_trigger = state.last_error = ''
        state.last_shape = state.last_observed = out
        state.pose = 'standing'
        state.pending_pose = state.pose_wait_reason = ''
        state.pose_wait_samples = state.calibration_samples = 0
        state.calibration = None
        state.network_dimensions = (out.width, out.height)
        state.writes += 1
        self.record(uid, 'apply', out, scale=scale, pose=state.pose)

    def request_reset(self, uid, reason, shape=None):
        state = self.states.get(uid)
        if state is None:
            return reason
        if not state.reset_trigger:
            state.reset_trigger = reason
            self.record(uid, 'reset_requested', shape, reason=reason)
        if not state.pending_reset:
            state.pending_reset = reason
        # Release dimensions immediately; the server may now be in another pose.
        state.network_dimensions = None
        return state.pending_reset

    def _pose_baseline(self, uid, state, current, pose):
        if pose in state.pose_baselines:
            state.pose_wait_reason = ''
            return state.pose_baselines[pose]
        if state.pending_pose != pose:
            state.pending_pose = pose
            state.pose_wait_samples = state.calibration_samples = 0
            state.calibration = None
            self.record(uid, 'pose_detected', current, pose=pose, previous_pose=state.pose)
        state.pose_wait_samples += 1
        if learnable_pose(current, pose, (state.width, state.height)):
            candidate = (current.width, current.height)
            if state.calibration is not None and close_dimensions(candidate, state.calibration):
                state.calibration_samples += 1
            else:
                state.calibration = candidate
                state.calibration_samples = 1
            if state.calibration_samples >= POSE_SETTLE_SAMPLES:
                state.pose_baselines[pose] = candidate
                state.pose_wait_reason = ''
                self.record(uid, 'pose_calibrated', current, pose=pose, baseline=candidate,
                            evidence='two consecutive coherent, flagged, normal-width samples')
                return candidate
        else:
            state.calibration_samples = 0
            state.calibration = None
        state.pose_wait_reason = f'Waiting for a coherent normal-width {pose} body ({state.pose_wait_samples}/{POSE_WAIT_LIMIT}).'
        state.network_dimensions = None
        return None

    def _environment_reason(self, player, current):
        if getattr(player, 'is_in_water', False) or getattr(player, 'is_in_lava', False):
            return 'Size reset requested after entering water or lava.'
        pose = native_pose(current)
        if pose not in SUPPORTED_POSES:
            return f'Size reset requested while {pose}.'
        # Public hints may be absent in a particular binding; positive conflicting
        # hints are a reason to stop, not a replacement for the native crawl flag.
        if getattr(player, 'is_gliding', False) or getattr(player, 'is_sleeping', False):
            return 'Gliding/sleeping: safe reset requested.'
        if getattr(player, 'is_swimming', False) and not current.crawling:
            return 'Swimming without a native crawling flag: safe reset requested.'
        if getattr(player, 'is_sneaking', False) and not (current.sneaking or current.crawling):
            return 'Public/native pose signals disagree; safe reset requested.'
        return None

    def reset(self, player, *, force=False) -> bool:
        uid = str(player.unique_id)
        state = self.states.get(uid)
        if not state:
            return True
        if state.runtime_id != int(player.runtime_id):
            self.forget(uid)
            return True
        state.network_dimensions = None
        try:
            current = self.backend.inspect(player)
            state.last_observed = current
            pose = native_pose(current)
            # Restore the appropriate UNscaled pose. Do not force a normal
            # standing box into a still-crawling player, or freeze it in metadata.
            normal = (state.width, state.height)
            if not force and pose in ('sneaking', 'crawling'):
                normal = self._pose_baseline(uid, state, current, pose)
                if normal is None:
                    state.pending_reset = 'Normal-size reset is waiting for a measured pose; return to open space and stand.'
                    return False
            if not force and requires_expansion(current, *normal):
                if not clear_air(player.dimension, *proposal(current, *normal)):
                    reason = 'Normal size is waiting for clear space. Walk out or use /sizepotions rescue.'
                    if state.pending_reset != reason:
                        self.record(uid, 'reset_deferred', current, reason=reason, target_pose=pose)
                    state.pending_reset = reason
                    state.last_error = ''
                    return False
            out = self.backend.resize(player, *normal, queue=True)
        except Exception as exc:
            error = f'{type(exc).__name__}: {exc}'
            state.failures += 1
            if error != state.last_error:
                self.record(uid, 'reset_error', state.last_observed, error=error)
            state.last_error = error
            self.request_reset(uid, 'Reset could not verify clearance or restoration; recovery remains pending.', state.last_observed)
            if isinstance(exc, NativeError):
                raise
            raise NativeError(error) from exc
        self.record(uid, 'reset', out, restored_pose=pose, restored_dimensions=normal)
        self.retired_dimensions[state.runtime_id] = normal
        del self.states[uid]
        return True

    def forget(self, uid):
        state = self.states.pop(uid, None)
        if state:
            self.retired_dimensions.pop(state.runtime_id, None)
            self.record(uid, 'forget', runtime_id=state.runtime_id)

    def maintain(self, player) -> str | None:
        uid = str(player.unique_id)
        state = self.states.get(uid)
        if state is None:
            return None
        if state.runtime_id != int(player.runtime_id):
            self.forget(uid)
            return 'Player changed. Size restored.'
        current = self.backend.inspect(player)
        state.last_observed = current
        state.samples += 1
        if str(player.dimension.name) != state.dimension:
            return self.request_reset(uid, 'Dimension changed. Restoring normal size.', current)
        reason = self._environment_reason(player, current)
        if reason:
            return self.request_reset(uid, reason, current)
        if state.pending_reset:
            state.network_dimensions = None
            return state.pending_reset
        pose = native_pose(current)
        normal = self._pose_baseline(uid, state, current, pose)
        if normal is None:
            if state.pose_wait_samples >= POSE_WAIT_LIMIT:
                return self.request_reset(uid, 'No coherent unscaled pose measurement arrived; return to open space and stand.', current)
            return None
        desired = (normal[0] * state.scale, normal[1] * state.scale)
        changed = pose != state.pose
        # Accept only the target or immediately preceding known pose shapes.
        # Flags changing slightly before dimensions is a permitted transition;
        # unknown dimensions without a corresponding flag are not guessed.
        previous = state.pose_baselines.get(state.pose, (state.width, state.height))
        candidates = [normal, desired, (state.last_shape.width, state.last_shape.height)]
        if changed:
            candidates.extend([previous, (previous[0] * state.scale, previous[1] * state.scale)])
        if not any(matches(current, dim) for dim in candidates):
            state.unrecognized_shape_changes += 1
            return self.request_reset(uid, 'Unrecognized engine pose/dimensions; resetting rather than guessing a new box.', current)
        needs_write = not matches(current, desired)
        # Check against the previous scaled body too: the engine may already
        # have expanded its raw box before this scheduler callback runs.
        expands = (requires_expansion(current, *desired)
                   or (changed and requires_expansion(state.last_shape, *desired)))
        if expands and not clear_air(player.dimension, *proposal(current, *desired)):
            state.clearance_blocks += 1
            return self.request_reset(uid, 'Scaled pose expansion is obstructed; recovery requested without enlarging the body.', current)
        if needs_write:
            if matches(current, (state.width, state.height)):
                state.overwrites += 1
            elif matches(current, normal) and not changed:
                state.pose_overwrites += 1
            out = self.backend.resize(player, *desired, queue=changed)
            state.writes += 1
        else:
            out = current
        old_pose = state.pose
        state.pose = pose
        state.last_shape = out
        state.network_dimensions = (out.width, out.height)
        state.pending_pose = state.pose_wait_reason = ''
        state.pose_wait_samples = state.calibration_samples = 0
        state.calibration = None
        if changed:
            state.pose_transitions += 1
            self.record(uid, 'pose_applied', out, pose=pose, previous_pose=old_pose,
                        baseline=normal, desired=desired, before=current.report())
        if state.samples % 20 == 0:
            self.record(uid, 'sample', out, pose=pose, overwrites=state.overwrites,
                        pose_overwrites=state.pose_overwrites, writes=state.writes,
                        before=current.report())
        return None

    def rescue(self, player):
        uid = str(player.unique_id)
        state = self.states.get(uid)
        if not state:
            return True
        anchor = state.anchor
        minimum = (anchor.x - state.width / 2, anchor.y, anchor.z - state.width / 2)
        maximum = (anchor.x + state.width / 2, anchor.y + state.height, anchor.z + state.width / 2)
        if not clear_air(anchor.dimension, minimum, maximum):
            raise NativeError('The saved starting spot is obstructed or unloaded. Move to clear space manually.')
        if not player.teleport(anchor):
            raise NativeError('Recovery teleport was cancelled or failed.')
        return self.reset(player)

    def report(self):
        return {
            'enabled': self.enabled, 'fault': self.fault,
            'backend': self.backend.details if self.backend else None,
            'scope': 'dry-land standing, sneaking and crawling',
            'clearance_api': 'Dimension.loaded_chunks; Chunk.x/z; Block.type: str',
            'preflight_probe': 'Read a loaded block and verify its string identifier before first native resize.',
            'engine_overwrites_meaning': 'Normal-standing overwrites only; pose overwrites and unrecognized shapes are counted separately.',
            'crawl_detection': f'Native Actor::getStatusFlag(ActorFlags::CRAWLING=114), separate from SWIMMING=57. ABI {COMPANION_ABI}.',
            'pose_policy': 'Follow actual native pose flags; measure each lower-profile baseline twice at normal width; never clear crawl inputs or flags.',
            'states': {uid: {
                'runtime_id': s.runtime_id, 'baseline': [s.width, s.height], 'scale': s.scale,
                'writes': s.writes, 'engine_overwrites': s.overwrites,
                'unrecognized_shape_changes': s.unrecognized_shape_changes, 'samples': s.samples,
                'pending_reset': s.pending_reset, 'reset_trigger': s.reset_trigger,
                'last_error': s.last_error, 'failures': s.failures,
                'native': s.last_shape.report(), 'native_snapshot_kind': 'last accepted write/readback',
                'last_observed': s.last_observed.report() if s.last_observed else None,
                'pose': s.pose, 'observed_pose': native_pose(s.last_observed) if s.last_observed else None,
                'pose_baselines': s.pose_baselines, 'pose_transitions': s.pose_transitions,
                'pose_overwrites': s.pose_overwrites, 'pending_pose': s.pending_pose,
                'pose_wait_reason': s.pose_wait_reason, 'pose_wait_samples': s.pose_wait_samples,
                'clearance_blocks': s.clearance_blocks, 'network_dimensions': s.network_dimensions,
            } for uid, s in self.states.items()},
            'recent_events': list(self.history),
        }
