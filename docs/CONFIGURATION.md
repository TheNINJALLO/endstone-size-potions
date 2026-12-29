# Server settings

[Overview](../README.md) · [Commands](../COMMANDS.md) · [Default config](../src/endstone_size_potions/config.toml)

Endstone creates `plugins/size_potions/config.toml` on first startup. Use the data folder printed by `/sp doctor` if your installation uses a different path. Back up this folder before editing it. Keep `potion-key.txt` private and unchanged across upgrades.

## Share bottles with every player

Version 1.0.1 defaults to the following setting, including when the line is absent from an older configuration.

```toml
require_use_permission = false
```

A bottle from this server can pass between players. The signature covers the potion and its size. It is independent of who holds the bottle. A normal water bottle with a matching display name does not activate the plugin.

To restrict use, change this setting to `true` and configure `ninjos.sizepotions.use` with your permissions manager. The node defaults to everyone. Deny it to the default group and grant it to the intended group. Keep `ninjos.sizepotions.admin` separate.

## Customize size and duration

For smaller changes and a two-minute effect, edit the existing lines below. Avoid duplicate keys.

```toml
shrink_scale = 0.75
growth_scale = 1.5
minimum_scale = 0.5
maximum_scale = 2.0
duration_seconds = 120
cooldown_seconds = 2
max_give_amount = 12
```

New bottles keep the exact size issued. Legacy shrink and growth bottles use the configured defaults. Duration is read when the player drinks, so an older tooltip may show a previous duration. Narrowing the limits can make an existing bottle unusable. An out-of-range bottle stays in the inventory.

| Setting | Default | Accepted values and effect |
| --- | ---: | --- |
| `shrink_scale` | `0.5` | At least the minimum and below 1. |
| `growth_scale` | `2.0` | Above 1 and at most the maximum. |
| `minimum_scale` | `0.25` | From 0.1 up to, but excluding, 1. |
| `maximum_scale` | `4.0` | Above 1 through 8. Native mode stays within 0.25× to 4×. |
| `duration_seconds` | `300` | 1–86,400 seconds for potions and timed commands without a duration. |
| `cooldown_seconds` | `2` | 0–60 seconds between size-changing drinks. Reset bottles bypass the cooldown. |
| `max_give_amount` | `36` | 1–64 bottles per recipient per grant. |
| `require_use_permission` | `false` | Check the use permission on the drinker when enabled. |
| `native_collision` | `true` | Try to scale collision dimensions on supported Linux servers. Set to `false` for visual effects only. |
| `reset_on_death` | `true` | Clear the effect on death. |
| `reset_on_quit` | `true` | Clear the effect on disconnect. With `false` an unexpired effect can resume on the same running server. |
| `milk_resets` | `true` | Let a milk bucket restore normal size. |
| `show_action_bar` | `false` | Display the scale and remaining time on the action bar. |
| `refresh_ticks` | `40` | 20–1,200 ticks between visual refreshes. |
| `reset_retries_ticks` | `40` | 20–200 ticks for resending normal dimensions. |

The server normally runs at 20 ticks per second. Use whole numbers for counts, seconds and ticks. Invalid limits, unknown settings and wrong value types fail validation.

## Apply a change

1. Have players stand in open space. Use `/playersize reset @a` and check `/playersize status @a`.
2. If a player is awaiting a reset, make room or use `/sp rescue "Player Name"` before continuing.
3. Run `/sp reload`. A successful reload clears effects. Check `/sp doctor` to confirm the access rule and collision mode.
4. Give yourself a small bottle, drop it to a regular player and have them drink it and run `/sp status`. Confirm they still cannot give themselves more potions.

Never post the potion key or an unreviewed server report in an issue.
