"""Test Home Assistant scenes."""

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
from homeassistant.util import yaml as yaml_util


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


EVENING = {
    "id": "evening",
    "name": "Evening",
    "entities": {
        "light.ceiling": {"state": "on", "brightness": 50},
        "light.window": "off",
    },
    "icon": "mdi:weather-night",
}
CLEANING = {
    "id": "cleaning",
    "name": "Cleaning",
    "entities": {"light.ceiling": {"state": "on", "brightness": 255}},
}


@pytest.fixture
async def scenes_path(hass: HomeAssistant, tmp_path: Path) -> Path:
    """Set up two scenes stored in scenes.yaml, and one defined elsewhere."""
    hass.config.config_dir = str(tmp_path)
    (tmp_path / "configuration.yaml").write_text(
        "scene: !include scenes.yaml\n"
        "scene manual:\n"
        "  - id: manual\n"
        "    name: Manual\n"
        "    entities:\n"
        "      light.ceiling: 'on'\n"
        "  - name: No ID\n"
        "    entities:\n"
        "      light.ceiling: 'on'\n"
    )
    path = tmp_path / "scenes.yaml"
    path.write_text(yaml_util.dump([EVENING, CLEANING]))
    assert await async_setup_component(hass, "scene", {"scene": {}})
    await hass.async_block_till_done()
    await hass.services.async_call("scene", SceneService.RELOAD, blocking=True)
    assert len(hass.states.async_entity_ids("scene")) == 4
    return path


async def _async_learn(hass: HomeAssistant, *entity_ids: str) -> Any:
    """Learn scenes and return the response."""
    return await hass.services.async_call(
        "scene",
        SceneService.LEARN,
        {"entity_id": list(entity_ids)},
        blocking=True,
        return_response=True,
    )


async def test_learn_service(hass: HomeAssistant, scenes_path: Path) -> None:
    """Test learning stores the current states and applies them."""
    hass.states.async_set(
        "light.ceiling",
        "on",
        {"brightness": 120, "color_mode": ColorMode.HS, "hs_color": (345, 75)},
    )
    hass.states.async_set("light.window", "on")

    assert await _async_learn(hass, "scene.evening") == {
        "scenes": {"scene.evening": {"skipped_entities": []}}
    }

    assert yaml_util.load_yaml(str(scenes_path)) == [
        {
            **EVENING,
            "entities": {
                "light.ceiling": {
                    "brightness": 120,
                    "color_mode": "hs",
                    "hs_color": [345, 75],
                    "state": "on",
                },
                "light.window": {"state": "on"},
            },
        },
        CLEANING,
    ]

    hass.states.async_set("light.ceiling", "off")
    turn_on_calls = async_mock_service(hass, "light", "turn_on")
    await hass.services.async_call(
        "scene", SceneService.TURN_ON, {"entity_id": "scene.evening"}, blocking=True
    )
    assert [
        call.data["brightness"]
        for call in turn_on_calls
        if call.data["entity_id"] == "light.ceiling"
    ] == [120]


@pytest.mark.parametrize("state", [STATE_UNAVAILABLE, STATE_UNKNOWN, None])
async def test_learn_service_skips_unavailable_entities(
    hass: HomeAssistant, scenes_path: Path, state: str | None
) -> None:
    """Test entities without a usable state keep their stored state."""
    hass.states.async_set("light.ceiling", "on", {"brightness": 10})
    if state is not None:
        hass.states.async_set("light.window", state)

    assert await _async_learn(hass, "scene.evening") == {
        "scenes": {"scene.evening": {"skipped_entities": ["light.window"]}}
    }

    assert yaml_util.load_yaml(str(scenes_path))[0]["entities"] == {
        "light.ceiling": {"brightness": 10, "state": "on"},
        "light.window": "off",
    }


async def test_learn_service_multiple_scenes(
    hass: HomeAssistant, scenes_path: Path
) -> None:
    """Test learning several scenes at once."""
    hass.states.async_set("light.ceiling", "on", {"brightness": 77})
    hass.states.async_set("light.window", "off")

    await _async_learn(hass, "scene.evening", "scene.cleaning")

    assert [
        scene["entities"]["light.ceiling"]
        for scene in yaml_util.load_yaml(str(scenes_path))
    ] == [{"brightness": 77, "state": "on"}] * 2


@pytest.mark.parametrize(
    ("entity_id", "translation_key"),
    [
        pytest.param("scene.manual", "entity_not_editable", id="defined elsewhere"),
        pytest.param("scene.no_id", "entity_not_editable", id="without ID"),
        pytest.param("scene.dynamic", "entity_not_editable", id="scene.create"),
        pytest.param("scene.missing", "entity_not_scene", id="missing"),
    ],
)
async def test_learn_service_not_editable(
    hass: HomeAssistant, scenes_path: Path, entity_id: str, translation_key: str
) -> None:
    """Test nothing is saved if one of the scenes can't be learned."""
    await hass.services.async_call(
        "scene",
        SceneService.CREATE,
        {
            SceneServiceArgument.SCENE_ID: "dynamic",
            SceneServiceArgument.ENTITIES: {"light.ceiling": "off"},
        },
        blocking=True,
    )
    hass.states.async_set("light.ceiling", "on", {"brightness": 1})

    with pytest.raises(ServiceValidationError) as err:
        await _async_learn(hass, "scene.evening", entity_id)

    assert err.value.translation_key == translation_key
    assert yaml_util.load_yaml(str(scenes_path)) == [EVENING, CLEANING]


async def test_learn_service_requires_admin(
    hass: HomeAssistant, scenes_path: Path, hass_read_only_user: MockUser
) -> None:
    """Test learning a scene requires an admin user."""
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            "scene",
            SceneService.LEARN,
            {"entity_id": "scene.evening"},
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )
    assert yaml_util.load_yaml(str(scenes_path)) == [EVENING, CLEANING]
