"""Create one form and decode its reply against the options actually shown."""
from __future__ import annotations

import json
from dataclasses import dataclass
from uuid import UUID

from endstone.form import Dropdown, ModalForm, Slider, TextInput

from .settings import Settings
from .tokens import Potion


def size_label(scale: float) -> str:
    if scale == 1:
        return "1x  Normal (reset)"
    return f"{scale:g}x  {'Shrink' if scale < 1 else 'Grow'}"


@dataclass(frozen=True)
class GiveMenu:
    recipients: tuple[tuple[UUID, str], ...]
    scales: tuple[float, ...]
    max_amount: int
    default_size: int

    @classmethod
    def create(cls, sender, players, settings: Settings, native: bool) -> GiveMenu:
        people = [(p.unique_id, p.name) for p in players if p.unique_id != sender.unique_id]
        people.sort(key=lambda row: row[1].casefold())
        people.insert(0, (sender.unique_id, f"Me ({sender.name})"))
        low, high = settings.minimum_scale, settings.maximum_scale
        if native:
            low, high = max(0.25, low), min(4.0, high)
        sizes = {low, high, settings.shrink_scale, settings.growth_scale, 1.0}
        sizes.update(i / 4 for i in range(1, 9))
        sizes.update(i / 2 for i in range(5, 17))
        scales = tuple(sorted(x for x in sizes if low <= x <= high))
        default = scales.index(settings.shrink_scale) if settings.shrink_scale in scales else 0
        return cls(tuple(people), scales, settings.max_give_amount, default)

    def form(self, on_submit) -> ModalForm:
        controls = [
            Dropdown("Potion size", [size_label(s) for s in self.scales], self.default_size),
            Dropdown("Give to", [name for _, name in self.recipients], 0),
        ]
        if self.max_amount > 1:
            controls.append(Slider("Bottles", 1, self.max_amount, 1, 1))
        controls.append(TextInput(
            "Custom size (optional, overrides preset)",
            f"{self.scales[0]:g} to {self.scales[-1]:g} or leave blank",
        ))
        return ModalForm("Give Size Potions", controls, submit_button="Give", on_submit=on_submit)

    def selection(self, reply: str) -> tuple[UUID, Potion, int]:
        error = "Invalid selection. Open /sp and try again."
        if not isinstance(reply, str) or len(reply) > 256:
            raise ValueError(error)
        try:
            values = json.loads(reply)
        except ValueError:
            raise ValueError(error) from None
        if not isinstance(values, list) or len(values) != (4 if self.max_amount > 1 else 3):
            raise ValueError(error)
        size, recipient = values[:2]
        amount = values[2] if self.max_amount > 1 else 1
        custom = values[-1]
        if (type(size) is not int or not 0 <= size < len(self.scales)
                or type(recipient) is not int or not 0 <= recipient < len(self.recipients)
                or type(amount) not in (int, float) or not 1 <= amount <= self.max_amount
                or int(amount) != amount or not isinstance(custom, str)):
            raise ValueError(error)
        scale = self.scales[size]
        if custom.strip():
            low, high = self.scales[0], self.scales[-1]
            try:
                scale = float(custom.strip().lower().removesuffix("x"))
            except ValueError:
                raise ValueError(f"Enter a size from {low:g} to {high:g}, or leave it blank.") from None
            if not low <= scale <= high:
                raise ValueError(f"Size must be between {low:g}x and {high:g}x.")
        return self.recipients[recipient][0], Potion.at(scale), int(amount)
