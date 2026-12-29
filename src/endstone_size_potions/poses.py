"""Pure pose classification/validation, not a Bedrock movement implementation.

Dimensions are measured from the flagged server actor, never invented from the
name of an animation. Client-side prediction is outside this module.
"""
from __future__ import annotations
import math
from .native_backend import Shape

SUPPORTED_POSES = frozenset(('standing', 'sneaking', 'crawling'))
POSE_SETTLE_SAMPLES = 2
POSE_WAIT_LIMIT = 10
TOLERANCE = 0.02


def native_pose(shape: Shape) -> str:
    # A dry crawl can carry both crawl and swimming flags. Keep both in reports,
    # but do not mistake a positively detected crawl for ordinary swimming.
    for flag, name in ((shape.riding, 'riding'), (shape.sleeping, 'sleeping'),
                       (shape.gliding, 'gliding'), (shape.crawling, 'crawling'),
                       (shape.swimming, 'swimming'), (shape.sneaking, 'sneaking')):
        if flag:
            return name
    return 'standing'


def close_dimensions(left, right) -> bool:
    return all(math.isfinite(a) and math.isfinite(b) and abs(a - b) < TOLERANCE
               for a, b in zip(left, right))


def coherent(shape: Shape) -> bool:
    values = (*shape.minimum, *shape.maximum, shape.width, shape.height)
    if not all(math.isfinite(x) for x in values):
        return False
    extents = tuple(hi - lo for lo, hi in zip(shape.minimum, shape.maximum))
    return (0.05 <= shape.width <= 32 and 0.05 <= shape.height <= 32
            and close_dimensions(extents, (shape.width, shape.height, shape.width)))


def matches(shape: Shape, dimensions) -> bool:
    return coherent(shape) and close_dimensions((shape.width, shape.height), dimensions)


def learnable_pose(shape: Shape, pose: str, standing: tuple[float, float]) -> bool:
    """Validation envelope for an UNscaled, flagged, lower-profile body.

    Matching the captured normal width is essential: learning from a scaled
    width would compound the multiplier. Height must actually be lower than the
    standing baseline. These are rejection checks, not fixed pose dimensions.
    """
    return (pose in ('sneaking', 'crawling') and native_pose(shape) == pose
            and coherent(shape) and abs(shape.width - standing[0]) < TOLERANCE
            and 0.05 <= shape.height < standing[1] - TOLERANCE)
