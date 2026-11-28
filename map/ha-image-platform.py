"""Map images for the Roborock Local integration.

The vacuum has no map geometry in its local protocol: ``GET_MAP_V1`` is
acknowledged with ``"ok"`` and the image itself is pushed over MQTT. So the
image is not produced here either -- it is rendered by our own map server
(``map/``) and this platform only mirrors it into Home
Assistant, which keeps the Lovelace card up to date without the vendor
cloud in the loop.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from aiohttp import ClientError, ClientTimeout

from homeassistant.components.image import ImageEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import RoborockLocalCoordinator
from .entity import RoborockLocalEntity

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

# Option name in the config entry and the default map server.
CONF_MAP_SERVER = "map_server"
DEFAULT_MAP_SERVER = os.environ.get("ROBOROCK_MAP_SERVER", "http://127.0.0.1:8099")

# How often the map server is asked whether a floor changed.
MAP_REFRESH_INTERVAL = 60


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the map image entities."""
    coordinator: RoborockLocalCoordinator = config_entry.runtime_data
    server = config_entry.options.get(
        CONF_MAP_SERVER, config_entry.data.get(CONF_MAP_SERVER, DEFAULT_MAP_SERVER)
    ).rstrip("/")
    _LOGGER.debug("Map images are served by %s", server)

    entities: dict[int, RoborockLocalMap] = {}

    @callback
    async def _sync_maps() -> None:
        """Create an entity per stored map and drop the ones that vanished."""
        current = {
            entry.get("mapFlag")
            for entry in (coordinator.data.maps if coordinator.data else [])
            if entry.get("mapFlag") is not None
        }

        for flag in [f for f in current if f not in entities]:
            entity = RoborockLocalMap(coordinator, flag, server)
            entities[flag] = entity
            async_add_entities([entity])

        for flag in [f for f in entities if f not in current]:
            entity = entities.pop(flag)
            hass.async_create_task(entity.async_remove())

    coordinator.async_add_listener(lambda: hass.async_create_task(_sync_maps()))
    await _sync_maps()


class RoborockLocalMap(RoborockLocalEntity, ImageEntity):
    """The rendered map image of one floor.

    Note: the ``_attr_*`` values are set on the instance, not in the class
    body. Home Assistant's ``CachedProperties`` metaclass turns any
    ``_attr_x`` class attribute into a property, which then shadows the
    cached property of the same name.
    """

    def __init__(
        self, coordinator: RoborockLocalCoordinator, flag: int, server: str
    ) -> None:
        """Initialise the map image entity."""
        super().__init__(coordinator, f"map_{flag}")
        # ImageEntity needs the hass instance and is not part of the
        # CoordinatorEntity constructor chain.
        ImageEntity.__init__(self, coordinator.hass)
        self._attr_content_type = "image/png"
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._flag = flag
        self._server = server
        self._image: bytes | None = None
        self._stamp: float | None = None
        self._task: asyncio.Task | None = None
        self._attr_name = self._map_name(flag)

    def _map_name(self, flag: int) -> str:
        """Return the friendly name of a floor."""
        names = getattr(self.coordinator, "map_names", None) or []
        if 0 <= flag < len(names):
            return names[flag]
        return f"Map {flag}"

    async def async_added_to_hass(self) -> None:
        """Start the refresh task."""
        await super().async_added_to_hass()
        self._task = self.hass.async_create_background_task(
            self._refresh_loop(), name=f"roborock_local_map_{self._flag}"
        )
        self.async_on_remove(self._cancel_task)
        await self.async_update_image()

    def _cancel_task(self) -> None:
        """Stop the refresh task when the entity goes away."""
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _refresh_loop(self) -> None:
        """Keep the image in sync with the map server."""
        while True:
            await asyncio.sleep(MAP_REFRESH_INTERVAL)
            await self.async_update_image()

    async def async_update_image(self) -> None:
        """Fetch the image when the map server has a newer one."""
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                f"{self._server}/status.json", timeout=ClientTimeout(total=10)
            ) as response:
                status = await response.json()
        except (ClientError, TimeoutError, ValueError) as err:
            _LOGGER.debug("Could not read the map status from %s: %s", self._server, err)
            return

        entry = next(
            (m for m in status.get("maps", []) if m.get("flag") == self._flag), None
        )
        if entry is None:
            return

        updated = entry.get("updated")
        if self._image is not None and updated == self._stamp:
            return

        try:
            async with session.get(
                f"{self._server}/map/{self._flag}.png", timeout=ClientTimeout(total=30)
            ) as response:
                if response.status != 200:
                    return
                image = await response.read()
        except (ClientError, TimeoutError) as err:
            _LOGGER.debug("Could not fetch the map image from %s: %s", self._server, err)
            return

        self._image = image
        self._stamp = updated
        self._attr_image_last_updated = dt_util.utcnow()
        self.async_write_ha_state()
        _LOGGER.debug("Updated map image for flag %s (%s bytes)", self._flag, len(image))

    async def async_image(self) -> bytes | None:
        """Return the cached map image."""
        if self._image is None:
            await self.async_update_image()
        return self._image

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the map details."""
        return {"map_flag": self._flag, "map_server": self._server}
