"""« En route » : la voiture roule, d'après la dernière trame LoRaWAN.

Créé pour les voitures dont le boîtier a un modem LoRaWAN, dès la première
trame reçue par le serveur. Le boîtier se coupe avec le contact : une voiture
dont la dernière trame dit « à l'arrêt » est garée.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import CarpoxConfigEntry
from .entity import CarpoxCarEntity
from .sensor import _time


async def async_setup_entry(hass: HomeAssistant, entry: CarpoxConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def add_new_cars() -> None:
        new = [c["id"] for c in coordinator.data["cars"] if c.get("live") and c["id"] not in known]
        known.update(new)
        async_add_entities(CarpoxMoving(coordinator, car_id) for car_id in new)

    add_new_cars()
    entry.async_on_unload(coordinator.async_add_listener(add_new_cars))


class CarpoxMoving(CarpoxCarEntity, BinarySensorEntity):
    _attr_translation_key = "moving"
    _attr_device_class = BinarySensorDeviceClass.MOVING

    def __init__(self, coordinator, car_id: str) -> None:
        super().__init__(coordinator, car_id, "moving")

    @property
    def _live(self) -> dict[str, Any] | None:
        car = self.car
        return None if car is None else car.get("live")

    @property
    def is_on(self) -> bool | None:
        live = self._live
        return None if live is None else not live["stopped"]

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        live = self._live
        if live is None:
            return None
        return {"trajet_badge": live["in_trip"], "a_bord": live["people"], "releve_le": _time(live["at"])}
