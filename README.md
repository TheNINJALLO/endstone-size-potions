# NinjOS Size Potions

Give players shrink, growth and reset potions on a Minecraft Bedrock server. Type **`/sp`** to pick a size, an online player and a bottle count. Anyone can drink a valid bottle dropped by a friend with the default settings.

**[Download 1.0.1 for Linux x86_64](https://github.com/TheNINJALLO/endstone-size-potions/releases/download/v1.0.1/endstone_size_potions-1.0.1-py3-none-linux_x86_64.whl)** · [Release notes](https://github.com/TheNINJALLO/endstone-size-potions/releases/tag/v1.0.1) · [Commands and permissions](COMMANDS.md) · [Configuration](docs/CONFIGURATION.md)

[![Watch the 72-second Size Potions guide. The same Bedrock player at half, normal and double size.](docs/walkthrough.jpg)](https://github.com/TheNINJALLO/endstone-size-potions/releases/download/v1.0.1/Size-Potions-How-To.mp4)

[Download the narrated walkthrough](https://github.com/TheNINJALLO/endstone-size-potions/releases/download/v1.0.1/Size-Potions-How-To.mp4) · [English captions](docs/Size-Potions-How-To.en.srt)

The guide shows the in-game picker at **0:06**, custom sizes at **0:18**, sharing at **0:27** and direct size commands at **0:41**. The player and menu footage comes from Bedrock. The handoff illustrates an automated permission test with simulated players.

## Install or upgrade

| Component | Release target |
| --- | --- |
| Server | [Endstone 0.11.18](https://github.com/EndstoneMC/endstone/releases/tag/v0.11.18) with Bedrock Dedicated Server 1.26.71.1 |
| Platform | Linux x86_64 with the collision library included in the wheel |
| Clients | Bedrock 26.70 or 26.71 on protocol 2259 |
| Client setup | No resource pack, client mod or extra item pack needed |

1. If upgrading, move players into open space and restore normal size. Stop the server and back up `plugins/size_potions/`.
2. Download the [wheel](https://github.com/TheNINJALLO/endstone-size-potions/releases/download/v1.0.1/endstone_size_potions-1.0.1-py3-none-linux_x86_64.whl) and place it in `plugins/`. Remove older Size Potions wheels. Leave the new `.whl` file intact.
3. **Keep your original `potion-key.txt` and `config.toml`.** Existing bottles need the signing key from the server that issued them.
4. Start the server and run `/sp doctor` as an operator. Check that the writer is ready and that drinking access and native collision mode match your settings.

For a fresh installation, the plugin creates its data folder on first start. Release downloads include [SHA-256 checksums](https://github.com/TheNINJALLO/endstone-size-potions/releases/download/v1.0.1/SHA256SUMS.txt).

## Give your first potion

1. Enter **`/sp`** in game as an operator.
2. Choose **0.5× Shrink**, **1× Normal** or **2× Grow**. The default picker offers sizes from 0.25× through 4×. Enter `0.6` under **Custom size** for 60% of normal size.
3. Set **Give to** and **Bottles**, then press **Give**. To hand one over yourself, leave **Me** selected and drop the bottle from your inventory.
4. Select the bottle and hold **Use** to drink. Check your scale and remaining time with **`/sp status`**.

Effects last five minutes by default. Wait two seconds between size-changing drinks. A new size replaces the old one. Drink milk or a 1× potion to reset early.

## Who can do what?

| Action | Default access |
| --- | --- |
| Drink a signed potion, including a dropped bottle | Anyone with the bottle |
| Check personal status and help | Everyone with `ninjos.sizepotions.command` |
| Create bottles, change sizes directly or manage settings | Operators and players with `ninjos.sizepotions.admin` |

Version 1.0.1 skips the `ninjos.sizepotions.use` check unless `require_use_permission = true`. Existing configurations without that line allow sharing. To restrict drinking, [enable the check and set group permissions](docs/CONFIGURATION.md). Players can receive potions without becoming operators.

## Quick commands

| Goal | In-game command |
| --- | --- |
| Open the picker | `/sp` |
| Give yourself a growth potion | `/sp give grow` |
| Give a friend three 1.75× potions | `/sp give 1.75 "River Stone" 3` |
| Preview half size for two minutes | `/playersize set 0.5 120` |
| Restore everyone in open space | `/playersize reset @a` |

The [full command guide](COMMANDS.md) covers console syntax, permissions, targeting, inspection, rescue and reloading.

## Collision and recovery

Start standing on dry ground. On supported Linux builds the plugin scales standing, sneaking and crawling dimensions. Camera height, reach and automatic client crawling stay unchanged. Growth and restoration need enough clear space in loaded chunks.

- **A reset is pending.** Move into open space. If necessary, an admin can use `/sp rescue "Player Name"` to try the saved starting location.
- **The player looks smaller but still collides at normal size.** Check `/sp doctor`. If native checks fail, the plugin logs the reason and keeps visual sizing on supported protocols. Set `native_collision = false` for that mode intentionally.
- **A dropped bottle is denied.** Confirm version 1.0.1 and the drinking rule with `/sp doctor`. A signature error points to a changed bottle or missing original key. An unsupported protocol blocks sizing.

## Project

[Configuration reference](docs/CONFIGURATION.md) · [Build from source](docs/BUILD.md) · [Test results and limitations](TEST_RESULTS.md) · [Changelog](CHANGELOG.md) · [MIT license](LICENSE)

This is an independent Endstone plugin. Minecraft and its game assets belong to their respective owners. This project is unaffiliated with Mojang and Microsoft.
