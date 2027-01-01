# Size Potions 1.0.2 verification

The 0.11.19 and 0.11.18 SDK revisions have the same `ILevel` declaration. The 0.11.19 profile uses player lookup slot 76. Tests cover both server version strings, SDK selection and rejection of unsupported combinations.

The [release workflow](https://github.com/TheNINJALLO/endstone-size-potions/actions/workflows/release.yml) checks the source and installed wheel, then starts the packaged plugin in Linux BDS and requires `/sp doctor` to report the native backend bound. See `runtime-check.json` in the release for the tested wheel hash. Connected-player measurements below apply to their original versions.

# Size Potions 1.0.1 verification

Wheel SHA-256 `91b50c1441e535e48e86b40b823c457abf5cad19dc64e2a564cf9a4ff1c7cd10`.

All 48 tests passed against both the editable source and a separate installation
of the 1.0.1 wheel with Endstone 0.11.18. The transfer regression failed on 1.0.0
when the recipient's permission lookup returned false. In 1.0.1, a simulated
inventory transfer from an admin to a player with no permissions succeeded
for shrinking, growth, 1.75x and normal bottles. The recipient could not give
potions. Tests also verified legacy bottles, rejection of altered signatures,
existing config defaults, and opt-in permission enforcement after reload.

All 18 package entries were checked. The native library, collision controller,
packet codec and bottle signing code match 1.0.0 byte for byte. The 1.0.1
transfer checks used mocked players and real Endstone NBT types. A separate
1.0.1 run submitted three 0.6× bottles to an admin and transferred one to a
simulated guest whose permission lookups all returned false. The guest's
status showed 0.6× for 300 seconds. The guest could not issue bottles, and
milk restored 1×. A two-client drop, pickup and drink remains unverified.

## Bedrock client recording

A retail Bedrock 26.71 client connected to a temporary Endstone 0.11.18
server running BDS 1.26.71.1. The session loaded the Python code from the
1.0.1 wheel on Windows for visual testing. The server reported protocol 2259,
a ready writer, and drinking access for anyone with a signed bottle.

The client opened the actual `/sp` form, displayed the size dropdown and
selected the recipient and bottle controls. Direct `/playersize` commands
visibly changed scale in a fixed camera view. The recording includes resets
to normal and examples at 0.5×, 2× and 4×. The custom entry and handoff in
the guide are illustrations. The automated checks exercised submission and
drinking. The recording used visual mode. The release wheel targets Linux
x86_64, where the native measurements below were made with 1.0.0.

# Size Potions 1.0.0 verification

The tested wheel was `endstone_size_potions-1.0.0-py3-none-linux_x86_64.whl`.
Its SHA-256 was `9d78a3933e910e869c9eabac12f354358d41df75fb6fb0c8906c573c20f24cde`.

## Automated tests

All 42 pytest cases passed with Endstone 0.11.18 and Python 3.12. They cover
the menu, permissions, exact-size signing, legacy signatures, consumption
callbacks, cooldowns, milk, configuration, client checks, packet preservation,
inventory capacity, blocked growth and deferred restoration. The tests use
mock players and real Endstone form and NBT types. A separate install check
verified all 18 wheel entries, including their recorded hashes and sizes.

## Linux server run

Endstone 0.11.18 loaded the wheel in a temporary offline Linux x86_64 VM
with Python 3.12.16, BDS 1.26.71.1 and protocol 2259. Native collision scaling
started automatically. The bridge bound all 16 Endstone functions. Diagnostics,
manual collision switching, settings reload and shutdown completed successfully.
The server exited with status 0.

A temporary GameTest pack spawned a simulated player. The server dispatched
`sp` as that player and opened one four-control form. The test invoked the
form's submit callback with 1.75x and a quantity of three. It read three
signed 1.75x items back from that player's inventory. Seven separate item
creation and NBT round trips also passed, including reset and legacy bottles.

The test applied each multiplier to the simulated player through the collision
controller, read the live server dimensions, then reset and verified the original
height. Measurements below are rounded to two decimal places.

| Scale | Width in blocks | Height in blocks |
| --- | ---: | ---: |
| Normal | 0.60 | 1.80 |
| 0.25x | 0.15 | 0.45 |
| 0.5x | 0.30 | 0.90 |
| 0.75x | 0.45 | 1.35 |
| 1.25x | 0.75 | 2.25 |
| 2x | 1.20 | 3.60 |
| 4x | 2.40 | 7.20 |

Half-size was also maintained for ten server ticks before a successful reset.

## Scope

The simulated player reported an empty client version. Drinking was tested
through the automated event tests. The 1.0.0 run did not cover the rendered
menu, drinking animation, movement through tight spaces or how another
player sees the effect. The temporary pack and test
server are separate from the wheel. No GameTest setup is needed to play.
