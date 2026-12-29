"""Validated configuration and pure, independently testable state management."""
from __future__ import annotations

from dataclasses import dataclass, fields
import math
from typing import Any


@dataclass(frozen=True)
class Settings:
    shrink_scale: float = 0.5
    growth_scale: float = 2.0
    duration_seconds: int = 300
    minimum_scale: float = 0.25
    maximum_scale: float = 4.0
    cooldown_seconds: int = 2
    reset_on_death: bool = True
    reset_on_quit: bool = True
    milk_resets: bool = True
    show_action_bar: bool = False
    refresh_ticks: int = 40
    reset_retries_ticks: int = 40
    max_give_amount: int = 36
    native_collision: bool = True
    require_use_permission: bool = False

    @classmethod
    def from_mapping(cls, config: dict[str, Any]) -> Settings:
        if not isinstance(config, dict):
            raise ValueError("config.toml must contain a table")
        allowed = {f.name for f in fields(cls)}
        extra = set(config) - allowed
        if extra:
            raise ValueError("unknown config option(s): " + ", ".join(sorted(extra)))
        s = cls(**config)
        for name in ("shrink_scale", "growth_scale", "minimum_scale", "maximum_scale"):
            value = getattr(s, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{name} must be a finite number")
        if not 0.1 <= s.minimum_scale < 1 < s.maximum_scale <= 8:
            raise ValueError("scale limits must satisfy 0.1 <= minimum < 1 < maximum <= 8")
        if not s.minimum_scale <= s.shrink_scale < 1:
            raise ValueError("shrink_scale must be below 1 and within the limits")
        if not 1 < s.growth_scale <= s.maximum_scale:
            raise ValueError("growth_scale must exceed 1 and be within the limits")
        for name, minimum, maximum in (
            ("duration_seconds", 1, 86400), ("cooldown_seconds", 0, 60),
            ("refresh_ticks", 20, 1200), ("reset_retries_ticks", 20, 200),
            ("max_give_amount", 1, 64),
        ):
            value = getattr(s, name)
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(f"{name} must be an integer between {minimum} and {maximum}")
        for name in ("reset_on_death", "reset_on_quit", "milk_resets", "show_action_bar",
                     "native_collision", "require_use_permission"):
            if type(getattr(s, name)) is not bool:
                raise ValueError(f"{name} must be true or false")
        return s

    def validate_scale(self, scale: float) -> float:
        if (isinstance(scale, bool) or not isinstance(scale, (int, float))
                or not math.isfinite(scale) or not self.minimum_scale <= scale <= self.maximum_scale):
            raise ValueError(f"Scale must be {self.minimum_scale:g} to {self.maximum_scale:g}.")
        return float(scale)


@dataclass(frozen=True)
class SizeEffect:
    scale: float
    expires_at: float | None
    source: str

    def expired(self, now: float) -> bool:
        return self.expires_at is not None and now >= self.expires_at

    def remaining(self, now: float) -> int | None:
        return None if self.expires_at is None else max(0, math.ceil(self.expires_at - now))


class EffectBook:
    """Main-thread state. A new effect replaces the old one; durations do not stack."""
    def __init__(self) -> None:
        self.effects: dict[str, SizeEffect] = {}
        self.cooldowns: dict[str, float] = {}

    def apply(self, uid: str, scale: float, seconds: int, source: str, now: float) -> SizeEffect:
        if type(seconds) is not int or not 0 <= seconds <= 86400:
            raise ValueError("Duration must be 0 to 86400 seconds; 0 means until reset.")
        effect = SizeEffect(scale, None if seconds == 0 else now + seconds, source)
        self.effects[uid] = effect
        return effect

    def clear(self, uid: str) -> SizeEffect | None:
        return self.effects.pop(uid, None)

    def expired_ids(self, now: float) -> list[str]:
        return [uid for uid, effect in self.effects.items() if effect.expired(now)]

    def cooldown_remaining(self, uid: str, now: float) -> int:
        return max(0, math.ceil(self.cooldowns.get(uid, 0.0) - now))
