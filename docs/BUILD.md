# Build and verify

[Overview](../README.md) · [Verification history](../TEST_RESULTS.md) · [Release files](https://github.com/TheNINJALLO/endstone-size-potions/releases/tag/v1.0.2)

The source tree contains the Python plugin and the Linux x86_64 collision bridge. The published wheel contains both. Server operators can install the [release wheel](https://github.com/TheNINJALLO/endstone-size-potions/releases/download/v1.0.2/endstone_size_potions-1.0.2-py3-none-linux_x86_64.whl) directly.

## Development build

From the repository root, use a fresh Python 3.12 virtual environment.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install "endstone==0.11.19" "pytest>=8" build "setuptools>=77" wheel "ziglang==0.14.1"
python tools/build_release.py
python -m pytest -q
```

The script rebuilds `src/endstone_size_potions/native/libninjos_size_collision.so` from `native/collision.cpp`, builds the wheel in `dist/`, checks its contents and validates the exported bridge functions. Without Zig, a Linux x86_64 host with a C++17 compiler can use `c++`. The output always targets Linux x86_64.

## Compatibility

[Endstone v0.11.19](https://github.com/EndstoneMC/endstone/releases/tag/v0.11.19) supplies BDS 26.71. The [Bedrock protocol changelog](https://mojang.github.io/bedrock-protocol-docs/changelog/) lists protocol 2259 for 26.70 and 26.71. The packet writer reuses the older layout only for the metadata and packet prefixes it handles. Unsupported protocols block sizing.

The native player lookup follows [Endstone's ILevel declaration](https://github.com/EndstoneMC/endstone/blob/25983c3ab0504aff5f6eaa0b08b3b50693db3c28/src/bedrock/world/level/level_interface.h). The backend checks the build, protocol, functions and thread before using native code. Profiles for 0.11.10 / 26.45, 0.11.11 / 26.51 and 0.11.18 / 26.71 are retained. The current release targets 0.11.19 / 26.71.

## Check a deployment

- On a staging server run `/sp doctor`. Confirm `writer ready`, the expected drinking rule and `Native collision: ON` if you want physical scaling.
- Give yourself a 0.6× bottle with the form. Drop it to a non-operator and check that they can drink it, see the correct size with `/sp status` and reset with milk.
- In open space, test 0.5× and 2×. Compare `/sp inspect` measurements with the [Linux run](../TEST_RESULTS.md). Restore normal size between attempts.
- Check that a player without admin access cannot use `/sp give grow`. If your server enforces drinking permissions, repeat with a denied account.

When reporting a problem, include the plugin version, Endstone version, BDS version, client version, relevant settings and exact steps. Redact player identifiers and local paths. Keep server keys private.
