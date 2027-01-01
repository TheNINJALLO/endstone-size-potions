"""The server ABI and the client's packet format have separate allowlists."""
from __future__ import annotations

from dataclasses import dataclass
import re


ENDSTONE_01110_COMMIT = "8f84d6f5b556916597ed5b6b71329b2ed3ca8fc8"
ENDSTONE_01111_COMMIT = "37b395378d91d6d20f1c52bf9d79dbd20e152458"
ENDSTONE_01118_COMMIT = "d90d27a2add4991c5fd24c6440bf80f3bedc92e5"
ENDSTONE_01119_COMMIT = "25983c3ab0504aff5f6eaa0b08b3b50693db3c28"


@dataclass(frozen=True)
class NativeProfile:
    endstone: str
    minecraft_patch: int
    protocol: int
    source_commit: str
    lookup_slot: int = 75

    @property
    def description(self) -> str:
        return (f"Endstone {self.endstone} / BDS 26.{self.minecraft_patch} / "
                "Linux x86_64")


NATIVE_PROFILES = (
    NativeProfile("0.11.10", 45, 2169, ENDSTONE_01110_COMMIT),
    NativeProfile("0.11.11", 51, 2193, ENDSTONE_01111_COMMIT),
    # getRuntimeStrictEntity was inserted before getRuntimePlayer in ILevel.
    NativeProfile("0.11.19", 71, 2259, ENDSTONE_01119_COMMIT, lookup_slot=76),
    NativeProfile("0.11.18", 71, 2259, ENDSTONE_01118_COMMIT, lookup_slot=76),
)


def bedrock_patch(version: str) -> int | None:
    """Parse only this release family's complete version strings."""
    if not isinstance(version, str):
        return None
    match = re.fullmatch(r"(?:1\.)?26\.(\d+)(?:\.\d+)?", version.strip())
    return int(match.group(1)) if match else None


def select_native_profile(endstone: str, minecraft: str, protocol: int) -> NativeProfile:
    """Require a verified distribution + server patch + protocol combination."""
    patch = bedrock_patch(minecraft)
    if type(protocol) is int:
        for profile in NATIVE_PROFILES:
            if (endstone == profile.endstone and patch == profile.minecraft_patch
                    and protocol == profile.protocol):
                return profile
    raise ValueError(
        f"Unsupported native server combination: Endstone {endstone}, "
        f"BDS {minecraft}, protocol {protocol}. Supported native pairs: "
        "0.11.10 + BDS 26.45 / 2169, 0.11.11 + BDS 26.51 / 2193, "
        "0.11.18 or 0.11.19 + BDS 26.71 / 2259. Use the BDS supplied with Endstone."
    )


def client_matches_protocol(version: str, protocol: int = 2169) -> bool:
    """Exclude unverified and cross-protocol recipients before rewriting data.

    This is a closed version-family check, not a proxy protocol translator.
    """
    if type(protocol) is not int:
        return False
    patch = bedrock_patch(version)
    if protocol in (2168, 2169):
        return patch is not None and 40 <= patch <= 45
    if protocol == 2193:
        return patch in (50, 51)
    if protocol == 2259:
        return patch in (70, 71)
    return False


def client_version_description(protocol: int) -> str:
    if protocol in (2168, 2169):
        return "26.40-26.45"
    if protocol == 2193:
        return "26.50-26.51"
    if protocol == 2259:
        return "26.70-26.71"
    return "a supported same-protocol"
