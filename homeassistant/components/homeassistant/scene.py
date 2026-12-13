"""Allow users to set and activate scenes."""

from collections.abc import Mapping, ValuesView
from functools import partial
import logging
import os
from typing import Any, NamedTuple, cast, override

import probatio

from homeassistant import config as conf_util
from homeassistant.components.scene import (
    DOMAIN as SCENE_DOMAIN,
    STATES,
    Scene,
    SceneEntityStateAttribute,
    SceneService,
    SceneServiceArgument,
    async_get_scene_config_lock,
)
from homeassistant.const import (
    ATTR_STATE,
    CONF_ENTITIES,
    CONF_ICON,
    CONF_ID,
    CONF_NAME,
    CONF_PLATFORM,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    State,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_platform
from homeassistant.helpers.entity_platform import AddEntitiesCallback, EntityPlatform
from homeassistant.helpers.json import json_bytes
from homeassistant.helpers.service import (
    async_extract_entity_ids,
    async_register_admin_service,
)
from homeassistant.helpers.state import ReproduceStateOption, async_reproduce_state
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.loader import async_get_integration
from homeassistant.util.file import write_utf8_file_atomic
from homeassistant.util.json import json_loads
from homeassistant.util.yaml import dump, load_yaml

from .const import DOMAIN


def _convert_states(states: dict[str, Any]) -> dict[str, State]:
    """Convert state definitions to State objects."""
    result: dict[str, State] = {}

    for entity_id, info in states.items():
        entity_id = cv.entity_id(entity_id)

        if isinstance(info, dict):
            entity_attrs = info.copy()
            state = entity_attrs.pop(ATTR_STATE, None)
            attributes = entity_attrs
        else:
            state = info
            attributes = {}

        # YAML translates 'on' to a boolean
        # http://yaml.org/type/bool.html
        if isinstance(state, bool):
            state = STATE_ON if state else STATE_OFF
        elif not isinstance(state, str):
            raise probatio.Invalid(f"State for {entity_id} should be a string")

        result[entity_id] = State(entity_id, state, attributes)

    return result


def _ensure_no_intersection(value: dict[str, Any]) -> dict[str, Any]:
    """Validate that entities and snapshot_entities do not overlap."""
    if (
        SceneServiceArgument.SNAPSHOT_ENTITIES not in value
        or SceneServiceArgument.ENTITIES not in value
        or all(
            entity_id not in value[SceneServiceArgument.SNAPSHOT_ENTITIES]
            for entity_id in value[SceneServiceArgument.ENTITIES]
        )
    ):
        return value

    raise probatio.Invalid("entities and snapshot_entities must not overlap")


DATA_PLATFORM = "homeassistant_scene"
EVENT_SCENE_RELOADED = "scene_reloaded"
STATES_SCHEMA = probatio.All(dict, _convert_states)


PLATFORM_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_PLATFORM): DOMAIN,
        probatio.Required(STATES): probatio.All(
            probatio.EnsureList(),
            [
                probatio.Schema(
                    {
                        probatio.Optional(CONF_ID): cv.string,
                        probatio.Required(CONF_NAME): cv.string,
                        probatio.Optional(CONF_ICON): cv.icon,
                        probatio.Required(CONF_ENTITIES): STATES_SCHEMA,
                        probatio.Optional("metadata"): dict,
                    }
                )
            ],
        ),
    },
    extra=probatio.ALLOW_EXTRA,
)

CREATE_SCENE_SCHEMA = probatio.All(
    probatio.AtLeastOne(
        SceneServiceArgument.ENTITIES, SceneServiceArgument.SNAPSHOT_ENTITIES
    ),
    _ensure_no_intersection,
    probatio.Schema(
        {
            probatio.Required(SceneServiceArgument.SCENE_ID): cv.slug,
            probatio.Optional(SceneServiceArgument.ENTITIES, default={}): STATES_SCHEMA,
            probatio.Optional(
                SceneServiceArgument.SNAPSHOT_ENTITIES, default=[]
            ): cv.entity_ids,
        }
    ),
)

_LOGGER = logging.getLogger(__name__)


class SceneConfig(NamedTuple):
    """Object for storing scene config."""

    id: str | None
    name: str
    icon: str | None
    states: dict[str, State]


@callback
def scenes_with_entity(hass: HomeAssistant, entity_id: str) -> list[str]:
    """Return all scenes that reference the entity."""
    if DATA_PLATFORM not in hass.data:
        return []

    platform: EntityPlatform = hass.data[DATA_PLATFORM]

    scene_entities = cast(ValuesView[HomeAssistantScene], platform.entities.values())
    return [
        scene_entity.entity_id
        for scene_entity in scene_entities
        if entity_id in scene_entity.scene_config.states
    ]


@callback
def entities_in_scene(hass: HomeAssistant, entity_id: str) -> list[str]:
    """Return all entities in a scene."""
    if DATA_PLATFORM not in hass.data:
        return []

    platform: EntityPlatform = hass.data[DATA_PLATFORM]

    if (entity := platform.entities.get(entity_id)) is None:
        return []

    return list(cast(HomeAssistantScene, entity).scene_config.states)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up Home Assistant scene entries."""
    _process_scenes_config(hass, async_add_entities, config)

    # This platform can be loaded multiple times. Only first time register the service.
    if hass.services.has_service(SCENE_DOMAIN, SceneService.RELOAD):
        return

    # Store platform for later.
    platform = hass.data[DATA_PLATFORM] = entity_platform.async_get_current_platform()

    async def reload_config(call: ServiceCall) -> None:
        """Reload the scene config."""
        try:
            config = await conf_util.async_hass_config_yaml(hass)
        except (HomeAssistantError, FileNotFoundError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="scene_config_reload_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        integration = await async_get_integration(hass, SCENE_DOMAIN)

        conf = await conf_util.async_process_component_and_handle_errors(
            hass, config, integration
        )

        if not conf:
            return

        await platform.async_reset()

        # Extract only the config for the Home Assistant platform, ignore the rest.
        for p_type, p_config in conf_util.config_per_platform(conf, SCENE_DOMAIN):
            if p_type != DOMAIN:
                continue

            _process_scenes_config(hass, async_add_entities, p_config)

        hass.bus.async_fire(EVENT_SCENE_RELOADED, context=call.context)

    # Cannot be moved: scene actions are registered by the scene platform
    # pylint: disable-next=home-assistant-action-registered-outside-services-module
    async_register_admin_service(hass, SCENE_DOMAIN, SceneService.RELOAD, reload_config)

    async def apply_service(call: ServiceCall) -> None:
        """Apply a scene."""
        reproduce_options: dict[str, Any] = {}

        if SceneServiceArgument.TRANSITION in call.data:
            reproduce_options[ReproduceStateOption.TRANSITION] = call.data[
                SceneServiceArgument.TRANSITION
            ]

        await async_reproduce_state(
            hass,
            call.data[SceneServiceArgument.ENTITIES].values(),
            context=call.context,
            reproduce_options=reproduce_options,
        )

    # pylint: disable-next=home-assistant-action-registered-outside-services-module
    hass.services.async_register(
        SCENE_DOMAIN,
        SceneService.APPLY,
        apply_service,
        probatio.Schema(
            {
                probatio.Optional(SceneServiceArgument.TRANSITION): probatio.All(
                    probatio.Coerce(float), probatio.Clamp(min=0, max=6553)
                ),
                probatio.Required(SceneServiceArgument.ENTITIES): STATES_SCHEMA,
            }
        ),
    )

    async def create_service(call: ServiceCall) -> None:
        """Create a scene."""
        snapshot = call.data[SceneServiceArgument.SNAPSHOT_ENTITIES]
        entities = call.data[SceneServiceArgument.ENTITIES]

        for entity_id in snapshot:
            if (state := hass.states.get(entity_id)) is None:
                _LOGGER.warning(
                    "Entity %s does not exist and therefore cannot be snapshotted",
                    entity_id,
                )
                continue
            entities[entity_id] = State(entity_id, state.state, state.attributes)

        if not entities:
            _LOGGER.warning("Empty scenes are not allowed")
            return

        scene_config = SceneConfig(
            None, call.data[SceneServiceArgument.SCENE_ID], None, entities
        )
        entity_id = f"{SCENE_DOMAIN}.{scene_config.name}"
        if (old := platform.entities.get(entity_id)) is not None:
            if not isinstance(old, HomeAssistantScene) or not old.from_service:
                _LOGGER.warning("The scene %s already exists", entity_id)
                return
            await platform.async_remove_entity(entity_id)
        async_add_entities([HomeAssistantScene(hass, scene_config, from_service=True)])

    # pylint: disable-next=home-assistant-action-registered-outside-services-module
    hass.services.async_register(
        SCENE_DOMAIN, SceneService.CREATE, create_service, CREATE_SCENE_SCHEMA
    )

    async def delete_service(call: ServiceCall) -> None:
        """Delete a dynamically created scene."""
        entity_ids = await async_extract_entity_ids(call)

        for entity_id in entity_ids:
            scene = platform.entities.get(entity_id)
            if scene is None:
                raise ServiceValidationError(
                    translation_domain=SCENE_DOMAIN,
                    translation_key="entity_not_scene",
                    translation_placeholders={
                        "entity_id": entity_id,
                    },
                )
            assert isinstance(scene, HomeAssistantScene)
            if not scene.from_service:
                raise ServiceValidationError(
                    translation_domain=SCENE_DOMAIN,
                    translation_key="entity_not_dynamically_created",
                    translation_placeholders={
                        "entity_id": entity_id,
                    },
                )

            await platform.async_remove_entity(entity_id)

    # pylint: disable-next=home-assistant-action-registered-outside-services-module
    hass.services.async_register(
        SCENE_DOMAIN,
        SceneService.DELETE,
        delete_service,
        cv.make_entity_service_schema({}),
    )

    # pylint: disable-next=home-assistant-action-registered-outside-services-module
    async_register_admin_service(
        hass,
        SCENE_DOMAIN,
        SceneService.LEARN,
        partial(_async_learn_service, hass, platform),
        cv.make_entity_service_schema({}),
        supports_response=SupportsResponse.OPTIONAL,
    )


async def _async_learn_service(
    hass: HomeAssistant, platform: EntityPlatform, call: ServiceCall
) -> ServiceResponse:
    """Store the current state of a scene's entities in the scene."""
    scenes: list[HomeAssistantScene] = []
    for entity_id in await async_extract_entity_ids(call):
        scene = platform.entities.get(entity_id)
        if not isinstance(scene, HomeAssistantScene):
            raise ServiceValidationError(
                translation_domain=SCENE_DOMAIN,
                translation_key="entity_not_scene",
                translation_placeholders={"entity_id": entity_id},
            )
        scenes.append(scene)

    response: dict[str, Any] = {}
    if stored := [scene for scene in scenes if not scene.from_service]:
        response.update(await _async_learn_stored_scenes(hass, stored))
    for scene in scenes:
        if scene.from_service:
            response[scene.entity_id] = _learn_dynamic_scene(hass, scene)

    return {"scenes": response} if call.return_response else None


def _learn_dynamic_scene(
    hass: HomeAssistant, scene: HomeAssistantScene
) -> dict[str, list[str]]:
    """Store current states in a scene created with scene.create."""
    states: dict[str, State] = {}
    skipped: list[str] = []
    for entity_id, previous in scene.scene_config.states.items():
        if (current := _learnable_state(hass, entity_id)) is None:
            states[entity_id] = previous
            skipped.append(entity_id)
            continue
        states[entity_id] = State(entity_id, current.state, current.attributes)
    scene.scene_config = scene.scene_config._replace(states=states)
    return {"skipped_entities": skipped}


def _learnable_state(hass: HomeAssistant, entity_id: str) -> State | None:
    """Return the current state of an entity, if it can be stored in a scene."""
    if (state := hass.states.get(entity_id)) is None or state.state in (
        STATE_UNAVAILABLE,
        STATE_UNKNOWN,
    ):
        return None
    return state


def _scene_entity_config(state: State) -> dict[str, Any]:
    """Return the scene configuration of a state, as the scene editor stores it."""
    # Attributes may hold enums and tuples; round-trip through JSON so the
    # result contains only types that can be written to YAML.
    attributes = cast(dict[str, Any], json_loads(json_bytes(dict(state.attributes))))
    return {**attributes, ATTR_STATE: state.state}


def _read_scene_config(path: str) -> list[dict[str, Any]]:
    """Read the scene configuration file."""
    if not os.path.isfile(path):
        return []
    return cast(list[dict[str, Any]], load_yaml(path) or [])


def _write_scene_config(path: str, data: list[dict[str, Any]]) -> None:
    """Write the scene configuration file."""
    # Dump before opening the file, so a failing dump does not truncate it.
    contents = dump(data)
    write_utf8_file_atomic(path, contents)


async def _async_learn_stored_scenes(
    hass: HomeAssistant, scenes: list[HomeAssistantScene]
) -> dict[str, Any]:
    """Store current states in scenes defined in the scene configuration file.

    Either all scenes are updated, or none: every scene is looked up before
    the file is written.
    """
    path = hass.config.path(conf_util.SCENE_CONFIG_PATH)
    response: dict[str, Any] = {}

    async with async_get_scene_config_lock(hass):
        data = await hass.async_add_executor_job(_read_scene_config, path)
        by_id = {
            str(item[CONF_ID]): item
            for item in data
            if isinstance(item, dict) and CONF_ID in item
        }

        items: list[tuple[HomeAssistantScene, dict[str, Any]]] = []
        for scene in scenes:
            if scene.unique_id is None or (item := by_id.get(scene.unique_id)) is None:
                raise ServiceValidationError(
                    translation_domain=SCENE_DOMAIN,
                    translation_key="entity_not_in_scene_config",
                    translation_placeholders={
                        "entity_id": scene.entity_id,
                        "path": conf_util.SCENE_CONFIG_PATH,
                    },
                )
            items.append((scene, item))

        new_states: dict[str, dict[str, State]] = {}
        for scene, item in items:
            entities = item.get(CONF_ENTITIES) or {}
            skipped: list[str] = []
            for entity_id in list(entities):
                if (current := _learnable_state(hass, str(entity_id))) is None:
                    skipped.append(str(entity_id))
                    continue
                entities[entity_id] = _scene_entity_config(current)
            item[CONF_ENTITIES] = entities
            new_states[scene.entity_id] = _convert_states(entities)
            response[scene.entity_id] = {"skipped_entities": skipped}

        await hass.async_add_executor_job(_write_scene_config, path, data)

    # Update the scene entities in place instead of reloading every scene,
    # which would also remove the scenes created with scene.create.
    for scene, _ in items:
        scene.scene_config = scene.scene_config._replace(
            states=new_states[scene.entity_id]
        )
        scene.async_write_ha_state()

    return response


def _process_scenes_config(
    hass: HomeAssistant, async_add_entities: AddEntitiesCallback, config: dict[str, Any]
) -> None:
    """Process multiple scenes and add them."""
    # Check empty list
    scene_config: list[dict[str, Any]]
    if not (scene_config := config[STATES]):
        return

    async_add_entities(
        HomeAssistantScene(
            hass,
            SceneConfig(
                scene.get(CONF_ID),
                scene[CONF_NAME],
                scene.get(CONF_ICON),
                scene[CONF_ENTITIES],
            ),
        )
        for scene in scene_config
    )


class HomeAssistantScene(Scene):
    """A scene is a group of entities and the states we want them to be."""

    def __init__(
        self, hass: HomeAssistant, scene_config: SceneConfig, from_service: bool = False
    ) -> None:
        """Initialize the scene."""
        self.hass = hass
        self.scene_config = scene_config
        self.from_service = from_service

    @property
    @override
    def name(self) -> str:
        """Return the name of the scene."""
        return self.scene_config.name

    @property
    @override
    def icon(self) -> str | None:
        """Return the icon of the scene."""
        return self.scene_config.icon

    @property
    @override
    def unique_id(self) -> str | None:
        """Return unique ID."""
        return self.scene_config.id

    @property
    @override
    def extra_state_attributes(self) -> Mapping[str, Any]:
        """Return the scene state attributes."""
        attributes: dict[str, Any] = {
            SceneEntityStateAttribute.ENTITY_ID: list(self.scene_config.states)
        }
        if (unique_id := self.unique_id) is not None:
            attributes[SceneEntityStateAttribute.ID] = unique_id
        return attributes

    @override
    async def async_activate(self, **kwargs: Any) -> None:
        """Activate scene. Try to get entities into requested state."""
        await async_reproduce_state(
            self.hass,
            self.scene_config.states.values(),
            context=self._context,
            reproduce_options=kwargs,
        )
