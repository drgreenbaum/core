"""Test Home Assistant scenes."""

from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import patch

import probatio
import pytest
from pytest_homeassistant.common import (
    MockUser,
    async_capture_events,
    async_mock_service,
    patch_yaml_files,
)
import yaml

from homeassistant import config
from homeassistant.components.homeassistant import scene as ha_scene
from homeassistant.components.homeassistant.scene import EVENT_SCENE_RELOADED
from homeassistant.components.light import ColorMode
from homeassistant.components.scene import (
    SceneEntityStateAttribute,
    SceneService,
    SceneServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.setup import async_setup_component


async def test_reload_config_service(hass: HomeAssistant) -> None:
    """Test the reload config service."""
    assert await async_setup_component(hass, "scene", {})
    await hass.async_block_till_done()

    test_reloaded_event = async_capture_events(hass, EVENT_SCENE_RELOADED)

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={"scene": {"name": "Hallo", "entities": {"light.kitchen": "on"}}},
    ):
        await hass.services.async_call("scene", SceneService.RELOAD, blocking=True)
        await hass.async_block_till_done()

    assert hass.states.get("scene.hallo") is not None
    assert len(test_reloaded_event) == 1

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={"scene": {"name": "Bye", "entities": {"light.kitchen": "on"}}},
    ):
        await hass.services.async_call("scene", SceneService.RELOAD, blocking=True)
        await hass.async_block_till_done()

    assert len(test_reloaded_event) == 2
    assert hass.states.get("scene.hallo") is None
    assert hass.states.get("scene.bye") is not None


@pytest.mark.parametrize(
    ("files_patch", "expected_error"),
    [
        (
            {config.YAML_CONFIG_FILE: yaml.dump(["invalid", "config"])},
            "YAML file .*configuration.yaml does not contain a dict",
        ),
        ({"not_existing": "blabla"}, "File not found: .*configuration.yaml"),
    ],
)
async def test_reload_config_service_failed(
    hass: HomeAssistant, files_patch: dict[str, str], expected_error: str
) -> None:
    """Test error handling when the reload config service fails."""
    assert await async_setup_component(hass, "scene", {})
    await hass.async_block_till_done()

    with (
        patch_yaml_files(files_patch, True),
        pytest.raises(
            HomeAssistantError,
            match=(
                "Failed to reload the Home Assistant scene platform configuration - "
                f"{expected_error}"
            ),
        ),
    ):
        await hass.services.async_call("scene", SceneService.RELOAD, blocking=True)


async def test_apply_service(hass: HomeAssistant) -> None:
    """Test the apply service."""
    assert await async_setup_component(hass, "scene", {})
    # demo needs the homeassistant component, set up by scene in the background
    await hass.async_block_till_done()
    assert await async_setup_component(hass, "light", {"light": {"platform": "demo"}})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "scene",
        SceneService.APPLY,
        {SceneServiceArgument.ENTITIES: {"light.bed_light": "off"}},
        blocking=True,
    )

    assert hass.states.get("light.bed_light").state == "off"

    await hass.services.async_call(
        "scene",
        SceneService.APPLY,
        {
            SceneServiceArgument.ENTITIES: {
                "light.bed_light": {"state": "on", "brightness": 50}
            }
        },
        blocking=True,
    )

    state = hass.states.get("light.bed_light")
    assert state.state == "on"
    assert state.attributes["brightness"] == 50

    turn_on_calls = async_mock_service(hass, "light", "turn_on")
    await hass.services.async_call(
        "scene",
        SceneService.APPLY,
        {
            SceneServiceArgument.TRANSITION: 42,
            SceneServiceArgument.ENTITIES: {
                "light.bed_light": {"state": "on", "brightness": 50}
            },
        },
        blocking=True,
    )

    assert len(turn_on_calls) == 1
    assert turn_on_calls[0].domain == "light"
    assert turn_on_calls[0].service == "turn_on"
    assert turn_on_calls[0].data.get("transition") == 42
    assert turn_on_calls[0].data.get("entity_id") == "light.bed_light"
    assert turn_on_calls[0].data.get("brightness") == 50


async def test_create_service(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the create service."""
    assert await async_setup_component(
        hass,
        "scene",
        {"scene": {"name": "hallo_2", "entities": {"light.kitchen": "on"}}},
    )
    await hass.async_block_till_done()
    assert hass.states.get("scene.hallo") is None
    assert hass.states.get("scene.hallo_2") is not None

    await hass.services.async_call(
        "scene",
        SceneService.CREATE,
        {
            SceneServiceArgument.SCENE_ID: "hallo",
            SceneServiceArgument.ENTITIES: {},
            SceneServiceArgument.SNAPSHOT_ENTITIES: [],
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert "Empty scenes are not allowed" in caplog.text
    assert hass.states.get("scene.hallo") is None

    await hass.services.async_call(
        "scene",
        SceneService.CREATE,
        {
            SceneServiceArgument.SCENE_ID: "hallo",
            SceneServiceArgument.ENTITIES: {
                "light.bed_light": {"state": "on", "brightness": 50}
            },
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    scene = hass.states.get("scene.hallo")
    assert scene is not None
    assert scene.domain == "scene"
    assert scene.name == "hallo"
    assert scene.state == STATE_UNKNOWN
    assert scene.attributes.get(SceneEntityStateAttribute.ENTITY_ID) == [
        "light.bed_light"
    ]

    await hass.services.async_call(
        "scene",
        SceneService.CREATE,
        {
            SceneServiceArgument.SCENE_ID: "hallo",
            SceneServiceArgument.ENTITIES: {
                "light.kitchen_light": {"state": "on", "brightness": 100}
            },
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    scene = hass.states.get("scene.hallo")
    assert scene is not None
    assert scene.domain == "scene"
    assert scene.name == "hallo"
    assert scene.state == STATE_UNKNOWN
    assert scene.attributes.get(SceneEntityStateAttribute.ENTITY_ID) == [
        "light.kitchen_light"
    ]

    await hass.services.async_call(
        "scene",
        SceneService.CREATE,
        {
            SceneServiceArgument.SCENE_ID: "hallo_2",
            SceneServiceArgument.ENTITIES: {
                "light.bed_light": {"state": "on", "brightness": 50}
            },
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert "The scene scene.hallo_2 already exists" in caplog.text
    scene = hass.states.get("scene.hallo_2")
    assert scene is not None
    assert scene.domain == "scene"
    assert scene.name == "hallo_2"
    assert scene.state == STATE_UNKNOWN
    assert scene.attributes.get(SceneEntityStateAttribute.ENTITY_ID) == [
        "light.kitchen"
    ]


async def test_delete_service(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the delete service."""
    assert await async_setup_component(
        hass,
        "scene",
        {"scene": {"name": "hallo_2", "entities": {"light.kitchen": "on"}}},
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "scene",
        SceneService.CREATE,
        {
            SceneServiceArgument.SCENE_ID: "hallo",
            SceneServiceArgument.ENTITIES: {
                "light.bed_light": {"state": "on", "brightness": 50}
            },
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "scene",
            SceneService.DELETE,
            {
                "entity_id": "scene.hallo_3",
            },
            blocking=True,
        )

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "scene",
            SceneService.DELETE,
            {
                "entity_id": "scene.hallo_2",
            },
            blocking=True,
        )
    assert hass.states.get("scene.hallo_2") is not None

    assert hass.states.get("scene.hallo") is not None

    await hass.services.async_call(
        "scene",
        SceneService.DELETE,
        {
            "entity_id": "scene.hallo",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert hass.states.get("state.hallo") is None


async def test_snapshot_service(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the snapshot option."""
    assert await async_setup_component(hass, "scene", {"scene": {}})
    await hass.async_block_till_done()
    hass.states.async_set("light.my_light", "on", {"hs_color": (345, 75)})
    assert hass.states.get("scene.hallo") is None

    await hass.services.async_call(
        "scene",
        SceneService.CREATE,
        {
            SceneServiceArgument.SCENE_ID: "hallo",
            SceneServiceArgument.SNAPSHOT_ENTITIES: ["light.my_light"],
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    scene = hass.states.get("scene.hallo")
    assert scene is not None
    assert scene.attributes.get(SceneEntityStateAttribute.ENTITY_ID) == [
        "light.my_light"
    ]

    hass.states.async_set("light.my_light", "off", {"hs_color": (123, 45)})
    turn_on_calls = async_mock_service(hass, "light", "turn_on")
    await hass.services.async_call(
        "scene", "turn_on", {"entity_id": "scene.hallo"}, blocking=True
    )
    await hass.async_block_till_done()
    assert len(turn_on_calls) == 1
    assert turn_on_calls[0].data.get("entity_id") == "light.my_light"
    assert turn_on_calls[0].data.get("hs_color") == (345, 75)

    await hass.services.async_call(
        "scene",
        SceneService.CREATE,
        {
            SceneServiceArgument.SCENE_ID: "hallo_2",
            SceneServiceArgument.SNAPSHOT_ENTITIES: ["light.not_existent"],
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get("scene.hallo_2") is None
    assert (
        "Entity light.not_existent does not exist and therefore cannot be snapshotted"
        in caplog.text
    )

    await hass.services.async_call(
        "scene",
        SceneService.CREATE,
        {
            SceneServiceArgument.SCENE_ID: "hallo_3",
            SceneServiceArgument.ENTITIES: {
                "light.bed_light": {"state": "on", "brightness": 50}
            },
            SceneServiceArgument.SNAPSHOT_ENTITIES: ["light.my_light"],
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    scene = hass.states.get("scene.hallo_3")
    assert scene is not None
    assert "light.my_light" in scene.attributes.get(SceneEntityStateAttribute.ENTITY_ID)
    assert "light.bed_light" in scene.attributes.get(
        SceneEntityStateAttribute.ENTITY_ID
    )


async def test_ensure_no_intersection(hass: HomeAssistant) -> None:
    """Test that entities and snapshot_entities do not overlap."""
    assert await async_setup_component(hass, "scene", {"scene": {}})
    await hass.async_block_till_done()

    with pytest.raises(probatio.MultipleInvalid) as ex:
        await hass.services.async_call(
            "scene",
            SceneService.CREATE,
            {
                SceneServiceArgument.SCENE_ID: "hallo",
                SceneServiceArgument.ENTITIES: {
                    "light.my_light": {"state": "on", "brightness": 50}
                },
                SceneServiceArgument.SNAPSHOT_ENTITIES: ["light.my_light"],
            },
            blocking=True,
        )
    assert "entities and snapshot_entities must not overlap" in str(ex.value)
    assert hass.states.get("scene.hallo") is None


async def test_scenes_with_entity(hass: HomeAssistant) -> None:
    """Test finding scenes with a specific entity."""
    assert await async_setup_component(
        hass,
        "scene",
        {
            "scene": [
                {"name": "scene_1", "entities": {"light.kitchen": "on"}},
                {"name": "scene_2", "entities": {"light.living_room": "off"}},
                {
                    "name": "scene_3",
                    "entities": {"light.kitchen": "on", "light.living_room": "off"},
                },
            ]
        },
    )
    await hass.async_block_till_done()

    assert sorted(ha_scene.scenes_with_entity(hass, "light.kitchen")) == [
        "scene.scene_1",
        "scene.scene_3",
    ]


async def test_entities_in_scene(hass: HomeAssistant) -> None:
    """Test finding entities in a scene."""
    assert await async_setup_component(
        hass,
        "scene",
        {
            "scene": [
                {"name": "scene_1", "entities": {"light.kitchen": "on"}},
                {"name": "scene_2", "entities": {"light.living_room": "off"}},
                {
                    "name": "scene_3",
                    "entities": {"light.kitchen": "on", "light.living_room": "off"},
                },
            ]
        },
    )
    await hass.async_block_till_done()

    for scene_id, entities in (
        ("scene.scene_1", ["light.kitchen"]),
        ("scene.scene_2", ["light.living_room"]),
        ("scene.scene_3", ["light.kitchen", "light.living_room"]),
    ):
        assert ha_scene.entities_in_scene(hass, scene_id) == entities


async def test_config(hass: HomeAssistant) -> None:
    """Test passing config in YAML."""
    assert await async_setup_component(
        hass,
        "scene",
        {
            "scene": [
                {
                    "id": "scene_id",
                    "name": "Scene Icon",
                    "icon": "mdi:party",
                    "entities": {"light.kitchen": "on"},
                },
                {
                    "name": "Scene No Icon",
                    "entities": {"light.kitchen": {"state": "on"}},
                },
            ]
        },
    )
    await hass.async_block_till_done()

    icon = hass.states.get("scene.scene_icon")
    assert icon is not None
    assert icon.attributes["icon"] == "mdi:party"

    no_icon = hass.states.get("scene.scene_no_icon")
    assert no_icon is not None
    assert "icon" not in no_icon.attributes


def test_validator() -> None:
    """Test validators."""
    parsed = ha_scene.STATES_SCHEMA({"light.Test": {"state": "on"}})
    assert len(parsed) == 1
    assert "light.test" in parsed
    assert parsed["light.test"].entity_id == "light.test"
    assert parsed["light.test"].state == "on"


async def test_reload_config_service_invalid_config(hass: HomeAssistant) -> None:
    """Test the reload config service keeps the scenes when the config is invalid."""
    assert await async_setup_component(
        hass,
        "scene",
        {"scene": {"name": "Hallo", "entities": {"light.kitchen": "on"}}},
    )
    await hass.async_block_till_done()

    with (
        patch("homeassistant.config.load_yaml_config_file", return_value={}),
        patch(
            "homeassistant.config.async_process_component_and_handle_errors",
            return_value=None,
        ),
    ):
        await hass.services.async_call("scene", SceneService.RELOAD, blocking=True)
        await hass.async_block_till_done()

    assert hass.states.get("scene.hallo") is not None


async def test_reload_config_service_other_platform(hass: HomeAssistant) -> None:
    """Test the reload config service ignores the config of other scene platforms."""
    assert await async_setup_component(hass, "scene", {})
    await hass.async_block_till_done()

    with patch(
        "homeassistant.config.load_yaml_config_file",
        autospec=True,
        return_value={
            "scene": [
                {"name": "Hallo", "entities": {"light.kitchen": "on"}},
                {"platform": "hue", "name": "Bye"},
            ]
        },
    ):
        await hass.services.async_call("scene", SceneService.RELOAD, blocking=True)
        await hass.async_block_till_done()

    assert hass.states.get("scene.hallo") is not None
    assert hass.states.get("scene.bye") is None


async def test_scene_helpers_without_scenes(hass: HomeAssistant) -> None:
    """Test the scene helpers before the scene platform is set up."""
    assert ha_scene.scenes_with_entity(hass, "light.kitchen") == []
    assert ha_scene.entities_in_scene(hass, "scene.scene_1") == []


async def test_entities_in_unknown_scene(hass: HomeAssistant) -> None:
    """Test finding entities in a scene that does not exist."""
    assert await async_setup_component(
        hass,
        "scene",
        {"scene": [{"name": "scene_1", "entities": {"light.kitchen": "on"}}]},
    )
    await hass.async_block_till_done()

    assert ha_scene.entities_in_scene(hass, "scene.unknown") == []


def test_validator_boolean_states() -> None:
    """Test the validator converts boolean states."""
    parsed = ha_scene.STATES_SCHEMA({"light.on": True, "light.off": {"state": False}})

    assert parsed["light.on"].state == "on"
    assert parsed["light.off"].state == "off"


def test_validator_invalid_state() -> None:
    """Test the validator rejects states that are not strings."""
    with pytest.raises(
        probatio.Invalid, match="State for light.test should be a string"
    ):
        ha_scene.STATES_SCHEMA({"light.test": 5})


LEARN_SCENES = [
    {
        "id": "1001",
        "name": "Evening",
        "entities": {
            "light.ceiling": {"state": "on", "brightness": 50},
            "light.window": {"state": "off"},
        },
        "metadata": {"light.window": {"entity_only": True}},
    },
    {
        "id": "1002",
        "name": "Cleaning",
        "entities": {"light.ceiling": {"state": "on", "brightness": 255}},
    },
]


async def _async_setup_learn_scenes(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Set up two stored scenes and return a copy of their configuration file."""
    stored = deepcopy(LEARN_SCENES)
    assert await async_setup_component(hass, "scene", {"scene": deepcopy(stored)})
    await hass.async_block_till_done()
    return stored


async def test_learn_service_stored_scene(hass: HomeAssistant) -> None:
    """Test learning writes current states to the scene configuration file."""
    stored = await _async_setup_learn_scenes(hass)
    reloaded = async_capture_events(hass, EVENT_SCENE_RELOADED)
    await hass.services.async_call(
        "scene",
        SceneService.CREATE,
        {
            SceneServiceArgument.SCENE_ID: "dynamic",
            SceneServiceArgument.ENTITIES: {"light.ceiling": "off"},
        },
        blocking=True,
    )
    hass.states.async_set(
        "light.ceiling",
        "on",
        {
            "brightness": 120,
            "color_mode": ColorMode.HS,
            "hs_color": (345, 75),
            "friendly_name": "Ceiling",
        },
    )
    hass.states.async_set("light.window", "on")

    with (
        patch(
            "homeassistant.components.homeassistant.scene._read_scene_config",
            return_value=stored,
        ),
        patch(
            "homeassistant.components.homeassistant.scene._write_scene_config"
        ) as mock_write,
    ):
        response = await hass.services.async_call(
            "scene",
            SceneService.LEARN,
            {"entity_id": "scene.evening"},
            blocking=True,
            return_response=True,
        )

    assert response == {"scenes": {"scene.evening": {"skipped_entities": []}}}
    mock_write.assert_called_once()
    _, written = mock_write.call_args.args
    assert written[0] == {
        "id": "1001",
        "name": "Evening",
        "entities": {
            "light.ceiling": {
                "brightness": 120,
                "color_mode": "hs",
                "hs_color": [345, 75],
                "friendly_name": "Ceiling",
                "state": "on",
            },
            "light.window": {"state": "on"},
        },
        "metadata": {"light.window": {"entity_only": True}},
    }
    # The other scene in the file is left untouched.
    assert written[1] == LEARN_SCENES[1]
    # Yaml can represent what was written.
    yaml.safe_dump(written)

    # The scene entity uses the learned states without a reload, so
    # dynamically created scenes survive.
    assert not reloaded
    assert hass.states.get("scene.dynamic") is not None
    hass.states.async_set("light.ceiling", "off")
    turn_on_calls = async_mock_service(hass, "light", "turn_on")
    await hass.services.async_call(
        "scene", "turn_on", {"entity_id": "scene.evening"}, blocking=True
    )
    assert any(
        call.data.get("entity_id") == "light.ceiling"
        and call.data.get("brightness") == 120
        for call in turn_on_calls
    )


@pytest.mark.parametrize("state", [STATE_UNAVAILABLE, STATE_UNKNOWN, None])
async def test_learn_service_keeps_unavailable_entities(
    hass: HomeAssistant, state: str | None
) -> None:
    """Test entities that are not available keep their previous target state."""
    stored = await _async_setup_learn_scenes(hass)
    hass.states.async_set("light.ceiling", "on", {"brightness": 10})
    if state is not None:
        hass.states.async_set("light.window", state)

    with (
        patch(
            "homeassistant.components.homeassistant.scene._read_scene_config",
            return_value=stored,
        ),
        patch(
            "homeassistant.components.homeassistant.scene._write_scene_config"
        ) as mock_write,
    ):
        response = await hass.services.async_call(
            "scene",
            SceneService.LEARN,
            {"entity_id": "scene.evening"},
            blocking=True,
            return_response=True,
        )

    assert response == {
        "scenes": {"scene.evening": {"skipped_entities": ["light.window"]}}
    }
    _, written = mock_write.call_args.args
    assert written[0]["entities"] == {
        "light.ceiling": {"brightness": 10, "state": "on"},
        "light.window": {"state": "off"},
    }


async def test_learn_service_multiple_scenes(hass: HomeAssistant) -> None:
    """Test learning several scenes writes the file once."""
    stored = await _async_setup_learn_scenes(hass)
    hass.states.async_set("light.ceiling", "on", {"brightness": 77})
    hass.states.async_set("light.window", "off")

    with (
        patch(
            "homeassistant.components.homeassistant.scene._read_scene_config",
            return_value=stored,
        ),
        patch(
            "homeassistant.components.homeassistant.scene._write_scene_config"
        ) as mock_write,
    ):
        await hass.services.async_call(
            "scene",
            SceneService.LEARN,
            {"entity_id": ["scene.evening", "scene.cleaning"]},
            blocking=True,
        )

    mock_write.assert_called_once()
    _, written = mock_write.call_args.args
    for item in written:
        assert item["entities"]["light.ceiling"] == {"brightness": 77, "state": "on"}


async def test_learn_service_dynamic_scene(hass: HomeAssistant) -> None:
    """Test learning a scene created with scene.create stays in memory."""
    assert await async_setup_component(hass, "scene", {"scene": {}})
    await hass.async_block_till_done()
    hass.states.async_set("light.my_light", "on", {"brightness": 10})
    await hass.services.async_call(
        "scene",
        SceneService.CREATE,
        {
            SceneServiceArgument.SCENE_ID: "hallo",
            SceneServiceArgument.SNAPSHOT_ENTITIES: ["light.my_light"],
            SceneServiceArgument.ENTITIES: {"light.gone": "on"},
        },
        blocking=True,
    )
    hass.states.async_set("light.my_light", "on", {"brightness": 200})

    with patch(
        "homeassistant.components.homeassistant.scene._write_scene_config"
    ) as mock_write:
        response = await hass.services.async_call(
            "scene",
            SceneService.LEARN,
            {"entity_id": "scene.hallo"},
            blocking=True,
            return_response=True,
        )

    mock_write.assert_not_called()
    assert response == {"scenes": {"scene.hallo": {"skipped_entities": ["light.gone"]}}}

    hass.states.async_set("light.my_light", "off")
    turn_on_calls = async_mock_service(hass, "light", "turn_on")
    await hass.services.async_call(
        "scene", "turn_on", {"entity_id": "scene.hallo"}, blocking=True
    )
    assert any(
        call.data.get("entity_id") == "light.my_light"
        and call.data.get("brightness") == 200
        for call in turn_on_calls
    )


async def test_learn_service_scene_not_in_scene_config(hass: HomeAssistant) -> None:
    """Test scenes missing from the scene configuration file are rejected."""
    stored = await _async_setup_learn_scenes(hass)
    # The second scene is defined somewhere else, for example in a package.
    stored.pop(1)

    with (
        patch(
            "homeassistant.components.homeassistant.scene._read_scene_config",
            return_value=stored,
        ),
        patch(
            "homeassistant.components.homeassistant.scene._write_scene_config"
        ) as mock_write,
        pytest.raises(ServiceValidationError) as err,
    ):
        await hass.services.async_call(
            "scene",
            SceneService.LEARN,
            {"entity_id": ["scene.evening", "scene.cleaning"]},
            blocking=True,
        )

    assert err.value.translation_key == "entity_not_in_scene_config"
    # Nothing is written when one of the scenes cannot be learned.
    mock_write.assert_not_called()


async def test_learn_service_scene_without_id(hass: HomeAssistant) -> None:
    """Test scenes without an ID cannot be learned."""
    assert await async_setup_component(
        hass, "scene", {"scene": {"name": "No id", "entities": {"light.a": "on"}}}
    )
    await hass.async_block_till_done()

    with (
        patch(
            "homeassistant.components.homeassistant.scene._read_scene_config",
            return_value=[],
        ),
        pytest.raises(ServiceValidationError) as err,
    ):
        await hass.services.async_call(
            "scene", SceneService.LEARN, {"entity_id": "scene.no_id"}, blocking=True
        )
    assert err.value.translation_key == "entity_not_in_scene_config"


async def test_learn_service_not_a_scene(hass: HomeAssistant) -> None:
    """Test learning an entity that is not a Home Assistant scene."""
    await _async_setup_learn_scenes(hass)

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            "scene",
            SceneService.LEARN,
            {"entity_id": "scene.does_not_exist"},
            blocking=True,
        )
    assert err.value.translation_key == "entity_not_scene"


async def test_learn_service_requires_admin(
    hass: HomeAssistant, hass_read_only_user: MockUser
) -> None:
    """Test learning a scene requires an admin user."""
    await _async_setup_learn_scenes(hass)

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            "scene",
            SceneService.LEARN,
            {"entity_id": "scene.evening"},
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )


async def test_read_write_scene_config(hass: HomeAssistant, tmp_path: Path) -> None:
    """Test reading and writing the scene configuration file."""
    path = str(tmp_path / "scenes.yaml")
    assert ha_scene._read_scene_config(path) == []

    ha_scene._write_scene_config(path, deepcopy(LEARN_SCENES))
    assert ha_scene._read_scene_config(path) == LEARN_SCENES
