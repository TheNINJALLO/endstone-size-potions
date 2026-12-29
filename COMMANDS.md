# Size Potions command guide

[Overview](README.md) · [Video walkthrough](https://github.com/TheNINJALLO/endstone-size-potions/releases/download/v1.0.1/Size-Potions-How-To.mp4) · [Settings](docs/CONFIGURATION.md)

Use **`/sp`** in chat. It is the short name for `/sizepotions`. Players see help and admins see the bottle picker. Commands that begin with `/playersize` affect the player directly.

## Players

| Command | Result |
| --- | --- |
| `/sp help` | Show commands available to you. |
| `/sp status` | Show your size, time remaining and source, or a pending reset. |

Select a size potion and **hold Use** until you finish drinking. You can pick one up from another player. By default, you need no special grant to drink it. Check the multiplier in the item name before you drink.

The standard cooldown is two seconds. A new effect replaces the current effect. A 1× potion or milk restores normal size early. If a reset is pending, move into a clear area on dry ground.

## Give bottles as an admin

Enter `/sp`, `/sp menu` or `/sp give` in game. Pick **Potion size**, **Give to** and **Bottles**. Leave **Custom size** blank to use the preset, or enter a number like `0.6` to override it. Press **Give**.

The picker defaults to you and one bottle. It lists online players individually. If a player disconnects before you submit, reopen the menu. The count slider is hidden when the configured maximum is one.

```text
/sp give <size|shrink|grow|normal> [player] [amount]
```

| Example | What you get with the default settings |
| --- | --- |
| `/sp give shrink` | One 0.5× potion for yourself. |
| `/sp give grow @s 2` | Two 2× potions for yourself. |
| `/sp give 0.6 Morgan` | One 0.6× potion for Morgan. |
| `/sp give 1.75 "River Stone" 3` | Three 1.75× potions for River Stone. |
| `/sp give normal @a` | One reset potion for each online player. |

`growth` also means `grow`. `reset` also means `normal`. Numeric bottle sizes can end in `x`, as in `1.5x`. By default the range is 0.25× to 4×, and each recipient can receive up to 36 bottles per command. A full inventory stops delivery to that player. Read the delivered count before repeating a grant.

## Change a size immediately

```text
/playersize set <scale> [seconds] [player]
/playersize status [player]
/playersize reset [player]
```

| Example | Result |
| --- | --- |
| `/playersize set 0.5 120` | Shrink yourself to half size for two minutes. |
| `/playersize set 2 120 "River Stone"` | Double River Stone's size for two minutes. |
| `/playersize set 1.25 0 Morgan` | Set Morgan to 1.25× with no timer. |
| `/playersize status @a` | List the active sizes of everyone online. |
| `/playersize reset @a` | Request a safe reset for each online player. |

Use a plain number for the scale. Seconds must be an integer from 0 to 86,400. Omitting seconds uses `duration_seconds`. Zero disables expiry for that command only. Reset rules, reloads and restarts still apply.

## Target syntax

- Angle brackets mark a required value. Square brackets mark an optional one. Leave the brackets out when typing.
- Supply earlier arguments to reach later ones. Use `@s` as the recipient to give yourself multiple bottles. Specify seconds before a name in `/playersize set`.
- Use an online player's exact name, quotes around names with spaces, `@s` for yourself, or `@a` for everyone online. `/sp status` only checks you.
- At the server console, omit the leading slash and supply a name or `@a` for player commands. The picker is available only in game.

## Administration and diagnostics

| Command | Use |
| --- | --- |
| `/sp doctor` | Check the loaded version, protocol, drinking access, native collision mode and error counts. |
| `/sp inspect [player]` | Inspect native body dimensions, pose and recovery state on a supported server. |
| `/sp rescue [player]` | Try to restore the player at the saved starting location when a native reset is blocked. |
| `/sp collision on` | Enable native scaling for this session on a supported build. Reset current effects first. |
| `/sp collision off` | Request native resets and switch to visual scaling when safe. |
| `/sp reload` | Reread settings and clear active effects. Resolve native resets first. |
| `/sp export` | Write `collision-report.json` to the plugin data folder. Review it for identifiers and local paths before sharing. |

For a blocked reset, clear space around and above the player, check `/playersize status` and use `/sp rescue` if necessary. Check `/sp doctor` again after changing settings.

## Permission nodes

| Node | Default | Scope |
| --- | --- | --- |
| `ninjos.sizepotions.command` | Everyone | Access `/sp` and `/sizepotions`, help and personal status. |
| `ninjos.sizepotions.admin` | Operators | Give menu, bottle creation, direct sizing, diagnostics and configuration. |
| `ninjos.sizepotions.use` | Everyone | Drinking, only when `require_use_permission = true`. |

**Sharing on 1.0.1** works with `require_use_permission = false`, even when a permissions plugin denies the use node. To restrict drinking to a group, enable the check, deny the node to the default group, and grant it to the allowed group. Verify the effective permission in your permissions manager. Keep admin access limited to trusted staff.

[Return to the README](README.md)
