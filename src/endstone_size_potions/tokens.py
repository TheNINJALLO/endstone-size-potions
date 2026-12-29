"""Server-local potion identifiers. Names and lore are never authentication."""
from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass
from pathlib import Path
import secrets
from typing import Any

from .settings import Settings

MARKER = "ninjos:size_potion"
KINDS = ("shrink", "grow", "normal")


@dataclass(frozen=True)
class Potion:
    kind: str
    # Original bottles have no scale and follow the current config.
    scale: float | None = None

    @classmethod
    def at(cls, scale: float) -> Potion:
        if not 0.1 <= scale <= 8.0:
            raise ValueError("Invalid potion scale.")
        if scale == 1:
            return cls("normal")
        return cls("shrink" if scale < 1 else "grow", float(scale))

    def size(self, settings: Settings) -> float:
        if self.scale is not None:
            return settings.validate_scale(self.scale)
        if self.kind == "normal":
            return 1.0
        return settings.shrink_scale if self.kind == "shrink" else settings.growth_scale


def load_or_create_secret(path: Path) -> bytes:
    if not path.exists():
        # Exclusive creation avoids silently replacing another startup's secret.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(secrets.token_hex(32) + "\n")
    try:
        secret = bytes.fromhex(path.read_text(encoding="ascii").strip())
    except (ValueError, UnicodeError) as exc:
        raise ValueError("potion-key.txt is invalid; restore its backup, do not replace it") from exc
    if len(secret) != 32:
        raise ValueError("potion-key.txt must contain a 32-byte hexadecimal secret")
    return secret


def make_marker(potion: Potion, secret: bytes) -> dict[str, Any]:
    if potion.kind not in KINDS:
        raise ValueError("Unknown potion kind")
    marker = {"kind": potion.kind, "version": 1}
    message = f"ninjos-size-potions|1|{potion.kind}"
    if potion.scale is not None:
        if Potion.at(potion.scale) != potion:
            raise ValueError("The potion type and scale disagree.")
        # Round-trip a decimal string so NBT float rounding cannot change the signature.
        scale = repr(float(potion.scale))
        marker.update(version=2, scale=scale)
        message = f"ninjos-size-potions|2|{potion.kind}|{scale}"
    marker["signature"] = hmac.new(secret, message.encode("ascii"), hashlib.sha256).hexdigest()
    return marker


def read_marker(data: Any, secret: bytes) -> Potion | None:
    if not isinstance(data, dict):
        return None
    version, kind, mac = data.get("version"), data.get("kind"), data.get("signature")
    if type(version) is not int or version not in (1, 2) or not isinstance(kind, str) or kind not in KINDS:
        return None
    if not isinstance(mac, str) or len(mac) != 64 or not mac.isascii():
        return None
    if version == 1:
        if "scale" in data:
            return None
        potion = Potion(kind)
    else:
        value = data.get("scale")
        if not isinstance(value, str) or len(value) > 32:
            return None
        try:
            potion = Potion.at(float(value))
        except ValueError:
            return None
        if potion.kind != kind or potion.scale is None or repr(potion.scale) != value:
            return None
    expected = make_marker(potion, secret)["signature"]
    return potion if hmac.compare_digest(mac, expected) else None
