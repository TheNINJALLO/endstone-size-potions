# Changelog

## [1.0.2](https://github.com/TheNINJALLO/endstone-size-potions/releases/tag/v1.0.2)

Size Potions 1.0.2 adds Linux x86-64 collision support for Endstone 0.11.19 with BDS 1.26.71.1 and protocol 2259. Earlier native profiles remain available. Bottle format, permissions and configuration are unchanged.

## [1.0.1](https://github.com/TheNINJALLO/endstone-size-potions/releases/tag/v1.0.1)

- Anyone can drink a valid signed potion by default, including a bottle dropped by an admin. The rule applies to existing configurations with no `require_use_permission` setting.
- Set `require_use_permission = true` to enforce `ninjos.sizepotions.use`. Giving bottles and managing sizes still require `ninjos.sizepotions.admin`.
- `/sp doctor` reports the current drinking rule. Existing bottles remain valid with the original server key.

## 1.0.0

- Released the stable size picker for Endstone 0.11.18 and Bedrock Dedicated Server 26.71. Choose a size, recipient and quantity in one form.
- Added exact signed sizes and support for older signed bottles.
- Bundled the Linux x86_64 collision bridge and enabled it automatically on supported builds. Added diagnostics and safe restoration when space is limited.
