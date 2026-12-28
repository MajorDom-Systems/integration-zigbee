"""Unit tests driving ZigBeeController directly against the in-memory zigpy stub."""

import asyncio
import base64
import functools
import json
import threading
import time
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import conftest
import pytest
import pytest_asyncio
import zhaquirks
import zigpy.application
import zigpy.backups
import zigpy.device
import zigpy.endpoint
import zigpy.state as app_state
import zigpy.types as t
import zigpy.zcl
import zigpy.zdo.types as zdo_t
from conftest import DEVICE_ID, PARAM_ATTRIBUTE_ID, PARAM_COMMAND_ID, wait_for
from majordom_integration_sdk import (
    CommandRejectedError,
    DeviceIdTakenError,
    DeviceNotFoundError,
    DeviceUnreachableError,
    Endpoint,
    ImportMode,
    ImportPart,
    ImportSource,
    IntegrationUnavailableError,
    InvalidCommandError,
    Peripherals,
)
from majordom_integration_sdk.runtime import PeripheralState, Pinned, Runtime, StatusKind
from majordom_integration_sdk.schemas.command import DeviceCommand
from majordom_integration_sdk.schemas.parameter import Parameter, ParameterDataType
from majordom_integration_sdk.testing import RecordingControllerOutput, build_test_platform
from zigpy.config import (
    CONF_DEVICE,
    CONF_DEVICE_BAUDRATE,
    CONF_DEVICE_FLOW_CONTROL,
    CONF_DEVICE_PATH,
    CONF_NWK,
    CONF_NWK_CHANNEL,
)
from zigpy.exceptions import DeliveryError
from zigpy.profiles import zha, zll
from zigpy.zcl.clusters.closures import DoorLock, WindowCovering
from zigpy.zcl.clusters.general import Basic, Commissioning, GreenPowerProxy, LevelControl, OnOff
from zigpy.zcl.clusters.homeautomation import ElectricalMeasurement
from zigpy.zcl.clusters.hvac import Fan
from zigpy.zcl.clusters.lighting import Color
from zigpy.zcl.clusters.security import IasZone
from zigpy.zcl.clusters.smartenergy import Metering
from zigpy.zcl.foundation import DataTypeId, ZCLAttributeDef
from zigpy.zcl.foundation import Status as ZCLStatus

import majordom_zigbee
from majordom_zigbee import ZigBeeController, ZigpyDriver
from majordom_zigbee.listener import ZBAttributeUpdatedListener
from majordom_zigbee.mapper import ZigBeeMapper
from majordom_zigbee.model import ZBDevice, ZBDeviceIntegrationData, ZBDeviceState, ZBParameter
from majordom_zigbee.zigbee_spec import CATEGORIES, MAIN_PARAMETER_BY_CLUSTER

_NO_RADIO = patch("bellows.zigbee.application.ControllerApplication.new", side_effect=OSError("no radio"))


async def test_discovers_joining_device(zigbee):
    controller, output, _repo, _app = zigbee
    await controller.start_pairing_window(5)  # permit-join -> the stub simulates a device joining

    await wait_for(lambda: bool(output.received_discoveries))
    discovery = output.received_discoveries[-1]
    assert str(discovery.id) == DEVICE_ID
    assert discovery.integration == "zigbee"
    assert UUID(DEVICE_ID) in controller.discoveries


@pytest.mark.parametrize(
    "device_type, clusters, zone_type, category",
    [
        (zha.DeviceType.ON_OFF_LIGHT, [6, 8], None, "light"),
        (zha.DeviceType.DOOR_LOCK, [], None, "security"),
        (zha.DeviceType.ON_OFF_OUTPUT, [6, 0x0101], None, "security"),  # a lock by its cluster only
        (zha.DeviceType.WINDOW_COVERING_DEVICE, [0x0102], None, "security"),
        (zha.DeviceType.SMART_PLUG, [6], None, None),  # what it drives may be a garage door
        (zha.DeviceType.ON_OFF_OUTPUT, [6], None, None),
        (zha.DeviceType.ON_OFF_PLUG_IN_UNIT, [6, 0x0300], None, "light"),
        (zha.DeviceType.ON_OFF_SWITCH, [], None, "other"),  # type 0
        (zha.DeviceType.OCCUPANCY_SENSOR, [0x0406, 0x0402], None, "sensors"),
        (0x7777, [0x0402], None, "climate"),
        (0x7777, [6], None, None),
        (None, [], None, None),
        (zha.DeviceType.IAS_ZONE, [0x0500], IasZone.ZoneType.Motion_Sensor, "sensors"),
        (zha.DeviceType.IAS_ZONE, [0x0500, 0x0402], IasZone.ZoneType.Contact_Switch, "security"),
        (zha.DeviceType.IAS_ZONE, [0x0500, 0x0502], IasZone.ZoneType.Fire_Sensor, "fire_protection"),  # with a siren
        (zha.DeviceType.IAS_ZONE, [0x0500], IasZone.ZoneType.Water_Sensor, "leak_protection"),
        (zha.DeviceType.IAS_ZONE, [0x0500, 0x0402], None, None),  # maybe a door's contact: not read yet
        (zha.DeviceType.SMART_PLUG, [0xEF00], None, None),  # Tuya: may be a lock or a thermostat
        (zha.DeviceType.SMART_PLUG, [0xEF00, 0x0101], None, "security"),
    ],
)
async def test_offers_a_device_under_its_category(
    zigbee, device_type: int | None, clusters: list[int], zone_type: int | None, category: str | None
):
    controller, output, _repo, app = zigbee
    device = app.add_device(nwk=conftest.MOCK_NWK, ieee=conftest.MOCK_IEEE)
    endpoint = device.add_endpoint(1)
    endpoint.profile_id, endpoint.device_type = zha.PROFILE_ID, device_type
    for cluster in clusters:
        endpoint.add_input_cluster(cluster)
    if zone_type is not None:
        endpoint.in_clusters[IasZone.cluster_id].update_attribute(IasZone.AttributeDefs.zone_type.id, zone_type)

    controller.device_initialized(device)

    await wait_for(lambda: bool(output.received_discoveries))
    assert output.received_discoveries[-1].device_category == category


async def test_a_relay_with_a_button_is_offered_without_a_category(zigbee):
    controller, output, _repo, app = zigbee
    device = app.add_device(nwk=conftest.MOCK_NWK, ieee=conftest.MOCK_IEEE)
    for id, device_type in enumerate([zha.DeviceType.ON_OFF_OUTPUT, zha.DeviceType.ON_OFF_SWITCH], start=1):
        endpoint = device.add_endpoint(id)
        endpoint.profile_id, endpoint.device_type = zha.PROFILE_ID, device_type

    controller.device_initialized(device)

    await wait_for(lambda: bool(output.received_discoveries))
    assert output.received_discoveries[-1].device_category is None


def test_every_device_type_has_a_category_but_a_zone_and_what_only_switches_a_load():
    assert set(zha.DeviceType) - CATEGORIES[zha.PROFILE_ID].keys() == {
        zha.DeviceType.IAS_ZONE,
        zha.DeviceType.ON_OFF_OUTPUT,
        zha.DeviceType.LEVEL_CONTROLLABLE_OUTPUT,
        zha.DeviceType.MAIN_POWER_OUTLET,
        zha.DeviceType.SMART_PLUG,
        zha.DeviceType.ON_OFF_PLUG_IN_UNIT,
        zha.DeviceType.DIMMABLE_PLUG_IN_UNIT,
    }
    assert set(zll.DeviceType) - CATEGORIES[zll.PROFILE_ID].keys() == {
        zll.DeviceType.ON_OFF_PLUGIN_UNIT,
        zll.DeviceType.DIMMABLE_PLUGIN_UNIT,
    }


async def _discover(controller, output):
    await controller.start_pairing_window(5)
    await wait_for(lambda: bool(output.received_discoveries))
    return output.received_discoveries[-1]


def _draft(discovery, **fields) -> ZBDeviceState:
    """What the Hub hands pair_device: the user's form fields, the discovery id."""
    return ZBDeviceState.model_validate(
        {
            "id": uuid4(),
            "physical_id": discovery.id,
            "name": "Mock Device",
            "room_id": UUID(int=1),
            "transport": discovery.transport,
            "integration": "zigbee",
            "manufacturer": None,
            "parameters": [],
            "integration_data": ZBDeviceIntegrationData(),
            **fields,
        }
    )


async def _pair_as_the_hub(controller, output, repository, discovery, draft=None) -> ZBDeviceState:
    """pair_device, then the Hub's part: save, tell the app the device is connected, fetch and save what it read."""
    device = await controller.pair_device(discovery, draft or _draft(discovery), None)
    async with repository.session() as repo:
        await repo.save(device)
    if device.available:
        await output.controller_did_connect_device(controller, physical_id=device.physical_id)
    state = await controller.fetch(device)
    assert state is not None
    async with repository.session() as repo:
        await repo.save(state)
    return state


async def test_pairs_a_joined_device(zigbee):
    controller, output, repository, _app = zigbee
    discovery = await _discover(controller, output)
    draft = _draft(discovery, description="kept?")

    device = await controller.pair_device(discovery, draft, None)

    assert device is draft  # filled in place and returned
    assert discovery.id in controller.discoveries  # until the Hub saves it
    assert discovery.id not in controller._connected_devices
    assert device.physical_id == discovery.id
    assert device.integration_data.ieee == controller._mapper.convert_eui64_to_str(conftest.MOCK_IEEE)
    assert device.available
    assert device.name == "Mock Device" and device.room_id == UUID(int=1)  # the user's fields survive
    assert device.parameters == []  # fetch maps them


async def test_pairing_reports_nothing_about_the_device_and_leaves_the_repository_alone(zigbee):
    controller, output, repository, _app = zigbee
    discovery = await _discover(controller, output)
    await controller.pair_device(discovery, _draft(discovery), None)
    await asyncio.sleep(0.05)  # a background fetch would have reported by now
    assert output.connected_devices == [] and output.events == []
    async with repository.session() as repo:
        assert await repo.get(physical_id=discovery.id, as_=ZBDevice) is None


async def test_pairing_a_picked_record_never_changes_its_id(zigbee):
    controller, output, _repo, _app = zigbee
    discovery = await _discover(controller, output)
    picked = _draft(discovery, id=UUID(int=42))  # the record the user picked
    device = await controller.pair_device(discovery, picked, None)
    assert device.id == UUID(int=42)
    assert device.physical_id == discovery.id
    assert str(device.physical_id) == DEVICE_ID


async def test_a_taken_id_stops_pairing_before_the_device_is_touched(zigbee):
    controller, output, repository, _app = zigbee
    discovery = await _discover(controller, output)
    async with repository.session() as repo:
        await repo.save(_draft(discovery))  # another record holds the id
    other = _draft(discovery)
    with pytest.raises(DeviceIdTakenError):
        await controller.pair_device(discovery, other, None)
    assert discovery.id in controller.discoveries  # still pairable
    assert discovery.id not in controller._connected_devices


async def _pair(zigbee):
    controller, output, repository, app = zigbee
    discovery = await _discover(controller, output)
    await _pair_as_the_hub(controller, output, repository, discovery)
    return discovery


async def _param(repository, device_id, parameter_id):
    from majordom_zigbee.model import ZBDeviceState, ZBParameter

    async with repository.session() as repo:
        state = await repo.state(physical_id=device_id, as_=ZBDeviceState)
    param = next(p for p in state.parameters if str(p.id) == parameter_id)
    return ZBParameter.model_validate(param.model_dump())


async def _device(repository, device_id):
    from majordom_zigbee.model import ZBDevice

    async with repository.session() as repo:
        return await repo.get(physical_id=device_id, as_=ZBDevice)


async def test_sends_a_command_parameter(zigbee):
    from majordom_integration_sdk.schemas.command import DeviceCommand

    controller, output, repository, _app = zigbee
    discovery = await _pair(zigbee)
    device = await _device(repository, discovery.id)
    parameter = await _param(repository, discovery.id, PARAM_COMMAND_ID)

    # a ZCL command parameter (toggle) — no exception means the command reached the cluster
    await controller.send_command(
        DeviceCommand(device_id=device.id, parameter_id=UUID(PARAM_COMMAND_ID), value=None), device, parameter
    )


async def test_sends_an_attribute_write(zigbee):
    from majordom_integration_sdk.schemas.command import DeviceCommand

    controller, output, repository, _app = zigbee
    discovery = await _pair(zigbee)
    device = await _device(repository, discovery.id)
    parameter = await _param(repository, discovery.id, PARAM_ATTRIBUTE_ID)

    await controller.send_command(
        DeviceCommand(device_id=device.id, parameter_id=UUID(PARAM_ATTRIBUTE_ID), value=0), device, parameter
    )


async def _send(zigbee, parameter_id, value=None, tamper=None):
    from majordom_integration_sdk.schemas.command import DeviceCommand

    controller, _output, repository, app = zigbee
    discovery = await _pair(zigbee)
    device = await _device(repository, discovery.id)
    if tamper:
        tamper(app)
    parameter = await _param(repository, discovery.id, parameter_id)
    command = DeviceCommand(device_id=device.id, parameter_id=UUID(parameter_id), value=value)
    await controller.send_command(command, device, parameter)


def _on_off_cluster(app):
    return app.devices[conftest.MOCK_IEEE].endpoints[1].in_clusters[OnOff.cluster_id]


def _patched(monkeypatch, name, replacement):
    return lambda app: monkeypatch.setattr(_on_off_cluster(app), name, replacement)


def _raising(error):
    async def raise_error(*_args, **_kwargs):
        raise error

    return raise_error


async def test_send_command_while_the_radio_is_down_is_an_unavailable_integration(zigbee):
    zigbee[0]._application = None
    with pytest.raises(IntegrationUnavailableError):
        await _send(zigbee, PARAM_COMMAND_ID)


@pytest.mark.parametrize("error", [DeliveryError("no ack"), TimeoutError()])
async def test_a_command_the_device_never_answers_is_unreachable(zigbee, monkeypatch, error):
    with pytest.raises(DeviceUnreachableError) as raised:
        await _send(zigbee, PARAM_COMMAND_ID, tamper=_patched(monkeypatch, "command", _raising(error)))
    assert raised.value.__cause__ is error


@pytest.mark.parametrize("error", [DeliveryError("no ack"), TimeoutError()])
async def test_an_attribute_write_the_device_never_answers_is_unreachable(zigbee, monkeypatch, error):
    with pytest.raises(DeviceUnreachableError) as raised:
        await _send(
            zigbee, PARAM_ATTRIBUTE_ID, value=0, tamper=_patched(monkeypatch, "write_attributes", _raising(error))
        )
    assert raised.value.__cause__ is error


@pytest.mark.parametrize("error", [ValueError("out of range"), TypeError("not an int")])
async def test_a_value_zigpy_cannot_serialise_is_an_invalid_command(zigbee, monkeypatch, error):
    with pytest.raises(InvalidCommandError) as raised:
        await _send(
            zigbee, PARAM_ATTRIBUTE_ID, value="x", tamper=_patched(monkeypatch, "write_attributes", _raising(error))
        )
    assert raised.value.__cause__ is error


async def test_an_unexpected_error_from_zigpy_is_not_wrapped(zigbee, monkeypatch):
    with pytest.raises(RuntimeError, match="boom"):
        await _send(zigbee, PARAM_COMMAND_ID, tamper=_patched(monkeypatch, "command", _raising(RuntimeError("boom"))))


async def test_a_failure_status_to_a_command_is_rejected(zigbee, monkeypatch):
    async def fail(*_args, **_kwargs):
        return SimpleNamespace(status=ZCLStatus.FAILURE)

    with pytest.raises(CommandRejectedError, match="FAILURE"):
        await _send(zigbee, PARAM_COMMAND_ID, tamper=_patched(monkeypatch, "command", fail))


async def test_a_failure_status_to_an_attribute_write_is_rejected(zigbee, monkeypatch):
    async def fail(*_args, **_kwargs):
        return [[SimpleNamespace(attrid=0x4001, status=ZCLStatus.READ_ONLY)]]

    with pytest.raises(CommandRejectedError, match="READ_ONLY"):
        await _send(zigbee, PARAM_ATTRIBUTE_ID, value=0, tamper=_patched(monkeypatch, "write_attributes", fail))


async def test_a_command_to_a_node_the_network_does_not_know_is_not_found(zigbee):
    with pytest.raises(DeviceNotFoundError):
        await _send(zigbee, PARAM_COMMAND_ID, tamper=lambda app: app.devices.pop(conftest.MOCK_IEEE))


async def test_a_command_without_a_value_for_an_attribute_is_invalid(zigbee):
    with pytest.raises(InvalidCommandError, match="No value"):
        await _send(zigbee, PARAM_ATTRIBUTE_ID)


async def test_unpairs_a_device(zigbee):
    controller, output, repository, app = zigbee
    discovery = await _pair(zigbee)
    device = await _device(repository, discovery.id)

    await controller.unpair(device)
    # the device is gone from the zigpy network
    from conftest import MOCK_IEEE

    assert MOCK_IEEE not in app.devices


async def test_unpair_tolerates_a_record_without_its_node(zigbee):
    controller, output, _repo, app = zigbee
    discovery = await _discover(controller, output)
    await controller.unpair(_draft(discovery))  # no ieee
    assert conftest.MOCK_IEEE in app.devices


async def test_unpair_of_an_unreachable_device_raises_and_changes_nothing_else(zigbee, monkeypatch):
    controller, output, repository, app = zigbee
    discovery = await _pair(zigbee)
    device = await _device(repository, discovery.id)

    async def unreachable(*_args, **_kwargs):
        raise TimeoutError

    monkeypatch.setattr(app, "remove", unreachable)
    with pytest.raises(DeviceUnreachableError):
        await controller.unpair(device)
    assert discovery.id in controller._connected_devices and controller._subscriptions[discovery.id]
    assert await _device(repository, discovery.id) is not None  # the record stays: the Hub decides


async def test_a_pairing_that_failed_halfway_is_retried_from_the_same_discovery(zigbee, monkeypatch):
    controller, output, repository, app = zigbee
    discovery = await _discover(controller, output)

    async def fail(*_args, **_kwargs):
        raise RuntimeError("boom")

    with monkeypatch.context() as patched:
        patched.setattr(controller, "check_device_id", fail)
        with pytest.raises(RuntimeError):
            await controller.pair_device(discovery, draft := _draft(discovery), None)
    await controller.unpair(draft)  # the Hub's rollback
    await controller.unpair(draft)  # and again: nothing more

    assert conftest.MOCK_IEEE in app.devices  # nothing undone: it stays joined
    assert controller.discoveries.keys() == {discovery.id}
    device = await _pair_as_the_hub(controller, output, repository, controller.discoveries[discovery.id])
    assert device.parameters and discovery.id in controller._connected_devices
    assert controller.discoveries == {}


async def test_a_pairing_the_hub_never_saved_is_retried_from_the_same_discovery(zigbee):
    controller, output, repository, app = zigbee
    discovery = await _discover(controller, output)
    await controller.unpair(await controller.pair_device(discovery, _draft(discovery), None))
    # the Hub failed to save it, and rolled it back: the node stays joined

    device = await _pair_as_the_hub(controller, output, repository, controller.discoveries[discovery.id])

    assert device.physical_id == discovery.id and discovery.id in controller._connected_devices
    assert controller.discoveries == {} and conftest.MOCK_IEEE in app.devices
    output.events.clear()
    _flip_the_switch(app)
    await asyncio.sleep(0.05)
    assert len(output.events) == 1  # subscribed once


async def test_fetch_returns_the_read_device_and_saves_and_reports_nothing(zigbee, monkeypatch):
    controller, output, repository, app = zigbee
    discovery = await _pair(zigbee)
    device = await _device(repository, discovery.id)
    on_off = controller._mapper.attribute_parameter_uuid(
        discovery.id, 1, OnOff.cluster_id, OnOff.AttributeDefs.on_off.id
    )
    _flip_the_switch(app)
    await asyncio.sleep(0.05)
    output.events.clear()

    def no_repository(_controller):
        raise AssertionError("fetch saves nothing")

    monkeypatch.setattr(controller, "platform", replace(controller.platform, make_device_repository=no_repository))
    state = await controller.fetch(device)

    assert state is not None and state.available
    assert (state.id, state.physical_id) == (device.id, device.physical_id)
    assert state.parameters_dict[on_off].value is True  # the current value, from the device
    assert len(state.parameters) > 1
    assert output.events == []  # the Hub compares and saves: nothing reported
    async with repository.session() as repo:
        assert (await repo.state(physical_id=discovery.id, as_=ZBDeviceState)).parameters_dict[
            on_off
        ].value is None  # untouched


async def test_fetch_keeps_the_main_parameter_the_user_picked(zigbee):
    controller, output, repository, _app = zigbee
    discovery = await _pair(zigbee)
    device = await _device(repository, discovery.id)
    picked = UUID(PARAM_ATTRIBUTE_ID)
    device.main_parameter = picked
    state = await controller.fetch(device)
    assert state is not None and state.main_parameter == picked


async def test_fetch_resubscribes_only_when_the_subscription_is_gone(zigbee, monkeypatch):
    controller, output, repository, app = zigbee
    discovery = await _pair(zigbee)
    device = await _device(repository, discovery.id)
    subscribe = AsyncMock(wraps=controller._subscribe)
    monkeypatch.setattr(controller, "_subscribe", subscribe)

    await controller.fetch(device)
    await controller.fetch(device)
    subscribe.assert_not_awaited()  # nothing lost: no second subscription

    controller._subscriptions.pop(discovery.id)  # as after a rebuilt device
    await controller.fetch(device)
    subscribe.assert_awaited_once()
    await controller.fetch(device)
    subscribe.assert_awaited_once()


async def test_fetch_of_a_sleeping_device_lists_its_parameters_and_leaves_it_as_it_was(zigbee, monkeypatch):
    controller, output, repository, app = zigbee
    discovery = await _pair(zigbee)
    device = await _device(repository, discovery.id)
    device.available = False  # not heard from for hours
    app.get_device(conftest.MOCK_IEEE).node_desc.logical_type = zdo_t.LogicalType.EndDevice
    reads = 0

    async def asleep(*_args, **_kwargs):
        nonlocal reads
        reads += 1
        raise TimeoutError

    monkeypatch.setattr(zigpy.zcl.Cluster, "read_attributes", asleep)
    output.events.clear()
    state = await controller.fetch(device)

    assert state is not None and not state.available  # it said nothing: as it was
    async with repository.session() as repo:
        paired = await repo.state(physical_id=discovery.id, as_=ZBDeviceState)
    assert state.parameters_dict.keys() == paired.parameters_dict.keys()  # from the interview
    assert all(p.value is None for p in state.parameters)  # unread: the Hub keeps the values it has
    assert reads == 1  # an end device that left a read unanswered is asleep: not asked again
    assert output.events == []


def _hub_json(state: ZBDeviceState) -> str:
    """The Hub's save of a read device: a python-mode dump, sets as lists, UUIDs as text, anything else raises."""

    def default(value: object) -> object:
        if isinstance(value, UUID):
            return str(value)
        if isinstance(value, set):
            return list(value)
        raise TypeError(f"{type(value).__name__} is not JSON")

    return json.dumps(state.model_dump(), default=default)


_PRODUCT_CODE = b"\x01\xffE27"  # Basic.product_code: an octet string


async def test_a_byte_string_attribute_reaches_the_hub_as_base64(zigbee, monkeypatch):
    monkeypatch.setattr(conftest, "MOCK_INPUT_CLUSTERS", [Basic.cluster_id, OnOff.cluster_id])
    controller, output, repository, app = zigbee
    discovery = await _pair(zigbee)
    device = await _device(repository, discovery.id)
    product_code = Basic.AttributeDefs.product_code.id
    parameter_id = controller._mapper.attribute_parameter_uuid(discovery.id, 1, Basic.cluster_id, product_code)

    async def read_attributes(cluster: zigpy.zcl.Cluster, attributes: list[int], **_kwargs):
        if cluster.cluster_id == Basic.cluster_id and product_code in attributes:
            return {product_code: t.LVBytes(_PRODUCT_CODE)}, {}
        return {}, {}

    monkeypatch.setattr(zigpy.zcl.Cluster, "read_attributes", read_attributes)
    state = await controller.fetch(device)

    assert state is not None
    _hub_json(state)  # one value the Hub can't encode loses every parameter of the device
    assert state.parameters_dict[parameter_id].value == base64.b64encode(_PRODUCT_CODE).decode()  # `data` is base64
    output.events.clear()
    basic = app.get_device(conftest.MOCK_IEEE).endpoints[1].in_clusters[Basic.cluster_id]
    basic._update_attribute(product_code, t.LVBytes(_PRODUCT_CODE))  # a report
    await wait_for(lambda: bool(output.events))
    assert [event.value for event in output.events] == [base64.b64encode(_PRODUCT_CODE).decode()]


@pytest.mark.parametrize(
    "value",
    [
        t.LVBytes(_PRODUCT_CODE),
        _PRODUCT_CODE,
        t.EUI64.convert("00:11:22:33:44:55:66:77"),
        t.LVList[t.uint8_t, t.uint8_t]([1, 2]),
        t.TimeOfDay(hours=1, minutes=2, seconds=3, hundredths=4),
        t.Bool.true,
        t.uint16_t(7),
        t.Single(1.5),
        t.CharacterString("lumi.sensor_magnet.aq2"),
        None,
    ],
)
def test_every_value_zigpy_hands_over_becomes_plain_json(value):
    normalized = ZigBeeMapper(lambda _: uuid4(), lambda *_: uuid4()).normalize_zigbee_value(value)
    assert type(normalized) in {bool, int, float, str, type(None)}
    json.dumps(normalized)


def _never_answers_level_control(on_off: bool = True):
    async def read_attributes(cluster: zigpy.zcl.Cluster, attributes: list[int], **_kwargs):
        if cluster.cluster_id == LevelControl.cluster_id:
            await asyncio.Event().wait()
        if OnOff.AttributeDefs.on_off.id in attributes:
            return {OnOff.AttributeDefs.on_off.id: t.Bool(on_off)}, {}
        return {}, {}

    return read_attributes


@pytest.mark.parametrize(("budget", "read_timeout"), [(0.5, 30), (30, 0.2)], ids=["fetch-budget", "read-timeout"])
async def test_a_fetch_keeps_what_was_read_in_its_time(zigbee, monkeypatch, budget, read_timeout):
    """The Hub gives a fetch 30 s: LevelControl never answers, what OnOff read is kept in time."""
    controller, _output, repository, _app = zigbee
    discovery = await _pair(zigbee)
    device = await _device(repository, discovery.id)
    mapper = controller._mapper
    on_off = mapper.attribute_parameter_uuid(discovery.id, 1, OnOff.cluster_id, OnOff.AttributeDefs.on_off.id)
    level = mapper.attribute_parameter_uuid(
        discovery.id, 1, LevelControl.cluster_id, LevelControl.AttributeDefs.current_level.id
    )
    monkeypatch.setattr(majordom_zigbee.controller, "_FETCH_BUDGET", budget, raising=False)
    monkeypatch.setattr(majordom_zigbee.controller, "_READ_TIMEOUT", read_timeout, raising=False)
    monkeypatch.setattr(zigpy.zcl.Cluster, "read_attributes", _never_answers_level_control())

    started = time.monotonic()
    async with asyncio.timeout(5):
        state = await controller.fetch(device)

    assert time.monotonic() - started < min(budget, read_timeout) + 0.5
    assert state is not None and state.available
    assert state.parameters_dict[on_off].value is True
    assert state.parameters_dict[level].value is None  # listed, unread: the Hub keeps its last value


def _with_green_power(app: zigpy.application.ControllerApplication):
    """A router's Green Power proxy endpoint, as IKEA bulbs list it."""
    endpoint = app.get_device(conftest.MOCK_IEEE).add_endpoint(242)
    endpoint.status = zigpy.endpoint.Status.ZDO_INIT
    endpoint.profile_id = 0xA1E0
    endpoint.add_input_cluster(GreenPowerProxy.cluster_id)


async def test_green_power_is_never_read_nor_exposed(zigbee, monkeypatch):
    monkeypatch.setattr(conftest, "MOCK_INPUT_CLUSTERS", [OnOff.cluster_id, GreenPowerProxy.cluster_id])
    controller, output, repository, app = zigbee
    read: list[tuple[int, int]] = []

    async def read_attributes(cluster: zigpy.zcl.Cluster, attributes: list[int], **_kwargs):
        read.append((cluster.endpoint.endpoint_id, cluster.cluster_id))
        return {}, {}

    monkeypatch.setattr(zigpy.zcl.Cluster, "read_attributes", read_attributes)
    discovery = await _discover(controller, output)
    _with_green_power(app)
    state = await _pair_as_the_hub(controller, output, repository, discovery)

    assert read and all(cluster_id != GreenPowerProxy.cluster_id and ep != 242 for ep, cluster_id in read)
    assert {(p.integration_data.endpoint_id, p.integration_data.cluster_id) for p in state.parameters} == {
        (1, OnOff.cluster_id)
    }


def _is_key(attribute: ZCLAttributeDef) -> bool:
    return attribute.zcl_type == DataTypeId.key128 or attribute.name.endswith("_key")


# Every standard cluster with a security key among its attributes: Commissioning's network and link keys, Green
# Power's link key, and whatever zigpy adds later
_KEY_CLUSTERS = sorted(
    cluster.cluster_id
    for cluster in zigpy.zcl.Cluster._registry.values()
    if any(_is_key(attribute) for attribute in cluster.attributes.values())
)


async def test_security_keys_are_never_read_reported_nor_exposed(zigbee, monkeypatch):
    assert {Commissioning.cluster_id, GreenPowerProxy.cluster_id} <= set(_KEY_CLUSTERS)
    monkeypatch.setattr(conftest, "MOCK_INPUT_CLUSTERS", [OnOff.cluster_id, *_KEY_CLUSTERS])
    controller, output, repository, app = zigbee
    requested: list[ZCLAttributeDef] = []

    async def read_attributes(cluster: zigpy.zcl.Cluster, attributes: list[int], **_kwargs):
        requested.extend(cluster.attributes[attribute_id] for attribute_id in attributes)
        return {attribute_id: b"\x00" * 16 for attribute_id in attributes}, {}

    monkeypatch.setattr(zigpy.zcl.Cluster, "read_attributes", read_attributes)
    discovery = await _pair(zigbee)
    async with repository.session() as repo:
        parameters = (await repo.state(physical_id=discovery.id, as_=ZBDeviceState)).parameters

    assert requested and not [attribute.name for attribute in requested if _is_key(attribute)]
    keys = {
        controller._mapper.attribute_parameter_uuid(discovery.id, 1, cluster_id, attribute.id)
        for cluster_id in _KEY_CLUSTERS
        for attribute in zigpy.zcl.Cluster._registry[cluster_id].attributes.values()
        if _is_key(attribute)
    }
    assert keys and not keys & {p.id for p in parameters}
    output.events.clear()
    commissioning = app.get_device(conftest.MOCK_IEEE).endpoints[1].in_clusters[Commissioning.cluster_id]
    commissioning._update_attribute(
        Commissioning.AttributeDefs.network_key.id, t.KeyData.convert(":".join(["00"] * 16))
    )
    _flip_the_switch(app)
    await wait_for(lambda: bool(output.events))
    await asyncio.sleep(0.05)
    assert [event.parameter_id for event in output.events] == [
        controller._mapper.attribute_parameter_uuid(discovery.id, 1, OnOff.cluster_id, OnOff.AttributeDefs.on_off.id)
    ]


async def _restart_with_the_device_last_seen(zigbee, monkeypatch, hours_ago: float | None, *, mains: bool = False):
    """Pairs the mock device, then starts Zigbee again on a network whose database says when it last heard from it."""
    controller, output, _repo, _app = zigbee
    discovery = await _pair(zigbee)
    await wait_for(lambda: discovery.id in output.connected_devices)
    await controller.stop()  # the Hub marks its devices unavailable
    output.connected_devices.clear()

    async def startup(app, *, auto_form: bool = False):  # zigpy loads the network's devices from its database
        device = conftest._make_mock_zb_device(app)
        if mains and (node_desc := device.node_desc):
            node_desc.mac_capability_flags |= zdo_t.NodeDescriptor.MACCapabilityFlags.MainsPowered
        device.last_seen = None if hours_ago is None else time.time() - hours_ago * 60 * 60

    monkeypatch.setattr(conftest._MockZigpyApp, "startup", startup)
    await controller.start()
    return discovery


@pytest.mark.parametrize(
    ("mains", "hours_ago", "connected"),
    [(True, 1, True), (True, 3, False), (False, 5, True), (False, 7, False), (False, None, False)],
)
async def test_a_start_reports_the_paired_devices_seen_lately_connected(
    zigbee, monkeypatch, mains, hours_ago, connected
):
    """Home Assistant's rule: seen within 2 h (mains) or 6 h (battery). One that left or died stays unavailable."""
    _controller, output, _repo, _app = zigbee
    discovery = await _restart_with_the_device_last_seen(zigbee, monkeypatch, hours_ago, mains=mains)
    assert output.connected_devices == ([discovery.id] if connected else [])
    assert output.lost_devices == []  # the Hub holds them unavailable already


async def test_a_start_saves_nothing_for_a_device_gone_from_the_network(zigbee, monkeypatch):
    controller, output, repository, _app = zigbee
    discovery = await _pair(zigbee)
    await controller.stop()

    async def startup(app, *, auto_form: bool = False):  # the network lost the device
        pass

    monkeypatch.setattr(conftest._MockZigpyApp, "startup", startup)
    await controller.start()

    assert (await _device(repository, discovery.id)).available  # the Hub marks it, not the integration
    assert output.connected_devices.count(discovery.id) == 1  # only the pairing's


async def test_any_message_from_a_device_seen_long_ago_brings_it_back(zigbee, monkeypatch):
    controller, output, _repo, _app = zigbee
    discovery = await _restart_with_the_device_last_seen(zigbee, monkeypatch, 7)
    assert output.connected_devices == []
    app = controller._application
    app.listener_event("handle_message", app.get_device(conftest.MOCK_IEEE), 260, OnOff.cluster_id, 1, 1, b"")
    await wait_for(lambda: output.connected_devices == [discovery.id])


def _flip_the_switch(app: zigpy.application.ControllerApplication):
    on_off = app.get_device(conftest.MOCK_IEEE).endpoints[1].in_clusters[OnOff.cluster_id]
    on_off._update_attribute(OnOff.AttributeDefs.on_off.id, t.Bool.true)


async def test_a_freshly_paired_devices_reports_reach_the_hub(zigbee):
    _controller, output, _repo, app = zigbee
    discovery = await _pair(zigbee)
    await wait_for(lambda: discovery.id in output.connected_devices)  # the fetch after pairing went through
    output.events.clear()
    _flip_the_switch(app)
    await wait_for(lambda: bool(output.events))
    assert [event.physical_id for event in output.events] == [discovery.id]


async def test_a_report_reaches_the_hub_once_however_often_the_device_rejoined(zigbee):
    controller, output, _repo, app = zigbee
    discovery = await _pair(zigbee)
    await wait_for(lambda: discovery.id in output.connected_devices)
    for _ in range(3):  # power cuts, a parent router rebooting: zigpy keeps a plain device's object
        controller.device_initialized(app.get_device(conftest.MOCK_IEEE))
    await asyncio.sleep(0.05)
    output.events.clear()
    _flip_the_switch(app)
    await asyncio.sleep(0.05)
    assert len(output.events) == 1


async def test_a_discovery_is_paired_as_zigpy_last_built_it(zigbee):
    controller, output, repository, app = zigbee
    discovery = await _discover(controller, output)
    rebuilt = conftest._make_mock_zb_device(app)  # interviewed again, and built anew (as with a quirk)
    controller.device_initialized(rebuilt)
    await _pair_as_the_hub(controller, output, repository, discovery)
    assert controller._connected_devices[discovery.id] is rebuilt


async def test_the_unpaired_timer_removes_a_device_that_never_became_a_discovery(zigbee):
    controller, output, _repo, app = zigbee  # its interview failed at start, or it joined twice within the timer
    app.remove = remove = AsyncMock()
    with patch("majordom_zigbee.controller.asyncio.sleep", AsyncMock()):
        await controller._disconnect_unpaired_discovery(UUID(DEVICE_ID), conftest.MOCK_IEEE)
    remove.assert_awaited_once_with(conftest.MOCK_IEEE)
    assert output.lost_discoveries == []  # the Hub never heard of it


async def test_the_unpaired_timer_removes_a_discovery_and_tells_the_hub(zigbee):
    controller, output, _repo, app = zigbee
    discovery = await _discover(controller, output)
    with patch("majordom_zigbee.controller.asyncio.sleep", AsyncMock()):
        await controller._disconnect_unpaired_discovery(discovery.id, conftest.MOCK_IEEE)
    assert conftest.MOCK_IEEE not in app.devices
    assert discovery.id not in controller.discoveries
    assert output.lost_discoveries == [discovery.id]


async def test_stop_ends_an_attribute_report_in_flight(zigbee):
    controller, output, _repo, app = zigbee
    cluster = conftest._make_mock_zb_device(app).endpoints[1].in_clusters[OnOff.cluster_id]

    async def busy(*_):  # the Hub still taking it
        await asyncio.Event().wait()

    output.controller_did_receive_events = busy
    before = asyncio.all_tasks()
    ZBAttributeUpdatedListener(controller, UUID(DEVICE_ID), cluster).attribute_updated(0, True, None)
    (report,) = asyncio.all_tasks() - before
    await controller.stop()
    assert report.cancelled()


def _move_ids(controller) -> tuple[str, list[str]]:
    """LevelControl.move's parameter id and its field (sub-parameter) ids on the mock device's endpoint 1."""
    device_id = UUID(DEVICE_ID)
    mapper = controller._mapper
    move = LevelControl.ServerCommandDefs.move
    return str(mapper.command_parameter_uuid(device_id, 1, LevelControl.cluster_id, move.id)), [
        str(mapper.command_field_uuid(device_id, 1, LevelControl.cluster_id, move.id, i))
        for i in range(len(move.schema.fields))
    ]


async def test_command_with_arguments_is_a_struct(zigbee):
    controller, _output, repository, _app = zigbee
    discovery = await _pair(zigbee)
    param_id, field_ids = _move_ids(controller)
    parameter = await _param(repository, discovery.id, param_id)

    assert parameter.data_type is ParameterDataType.struct
    fields = {f["name"]: f for f in parameter.fields}
    assert [str(f["id"]) for f in parameter.fields] == field_ids
    assert list(fields) == ["move_mode", "rate", "options_mask", "options_override"]
    # keys are the values sent to the device, values are display labels
    move_mode = Parameter.model_validate(fields["move_mode"])
    assert move_mode.valid_values == {member.value: member.name for member in LevelControl.MoveMode}


async def test_argument_less_command_stays_none(zigbee):
    _controller, _output, repository, _app = zigbee
    discovery = await _pair(zigbee)
    parameter = await _param(repository, discovery.id, PARAM_COMMAND_ID)  # OnOff.toggle

    assert parameter.data_type is ParameterDataType.none
    assert parameter.fields is None


async def _send_move(zigbee, value_by_field: dict[str, Any]) -> Any:
    controller, _output, repository, _app = zigbee
    discovery = await _pair(zigbee)
    device = await _device(repository, discovery.id)
    move = LevelControl.ServerCommandDefs.move
    param_id, _ = _move_ids(controller)
    parameter = await _param(repository, discovery.id, param_id)
    command_mock = cast(AsyncMock, zigpy.zcl.Cluster.command)
    command_mock.reset_mock()

    await controller.send_command(
        DeviceCommand(device_id=device.id, parameter_id=UUID(param_id), value=value_by_field), device, parameter
    )

    command_mock.assert_awaited_once()
    call = command_mock.await_args
    assert call is not None and call.args == (move.id,)
    # zigpy must accept the arguments as-is (it builds the wire struct from these kwargs)
    return move.schema(**call.kwargs)


async def test_struct_command_value_keyed_by_field_id_reaches_device(zigbee):
    controller, *_ = zigbee
    _, (move_mode, rate, options_mask, options_override) = _move_ids(controller)
    down = LevelControl.MoveMode.Down.value

    sent = await _send_move(zigbee, {move_mode: down, rate: 5, options_mask: 0, options_override: 0})

    assert sent.move_mode is LevelControl.MoveMode.Down
    assert sent.rate == 5


async def test_struct_command_value_keyed_by_field_name_still_works(zigbee):
    sent = await _send_move(zigbee, {"move_mode": 0, "rate": 7, "options_mask": 0, "options_override": 0})

    assert sent.move_mode is LevelControl.MoveMode.Up
    assert sent.rate == 7


@pytest.mark.parametrize(
    ("cluster", "command_id"),
    [(LevelControl, 0x04), (Color, 0x06), (WindowCovering, 0x05), (DoorLock, 0x00)],
    ids=lambda v: v.__name__ if isinstance(v, type) else str(v),
)
async def test_main_command_with_arguments_is_a_struct_button(zigbee, monkeypatch, cluster, command_id):
    monkeypatch.setattr(conftest, "MOCK_INPUT_CLUSTERS", [cluster.cluster_id])
    controller, _output, repository, _app = zigbee
    discovery = await _pair(zigbee)
    device = await _device(repository, discovery.id)
    zbcommand = cluster.server_commands[command_id]
    mapper = controller._mapper
    param_id = str(mapper.command_parameter_uuid(discovery.id, 1, cluster.cluster_id, command_id))
    names = {
        str(mapper.command_field_uuid(discovery.id, 1, cluster.cluster_id, command_id, i)): field.name
        for i, field in enumerate(zbcommand.schema.fields)
    }
    expected = MAIN_PARAMETER_BY_CLUSTER[cluster.cluster_id].default_arguments

    assert str(device.main_parameter) == param_id
    stored = await _param(repository, discovery.id, param_id)
    main = ZBParameter.model_validate(stored.model_dump(mode="json"))  # the stored round trip
    assert main.data_type is ParameterDataType.struct
    assert main.can_be_main_parameter
    # a single dict default_value is a one-value button keyed by sub-parameter id
    assert isinstance(main.default_value, dict)
    assert {names[key]: value for key, value in main.default_value.items()} == expected

    cycle = main.main_cycle
    assert cycle is not None and len(cycle) == 1
    command_mock = cast(AsyncMock, zigpy.zcl.Cluster.command)
    command_mock.reset_mock()
    await controller.send_command(
        DeviceCommand(device_id=device.id, parameter_id=UUID(param_id), value=cycle[0]), device, main
    )
    call = command_mock.await_args
    assert call is not None and call.args == (command_id,) and call.kwargs == expected
    zbcommand.schema(**call.kwargs)


async def test_attribute_enum_valid_values_map_value_to_label(zigbee, monkeypatch):
    monkeypatch.setattr(conftest, "MOCK_INPUT_CLUSTERS", [Fan.cluster_id])
    controller, _output, repository, _app = zigbee
    discovery = await _pair(zigbee)
    device = await _device(repository, discovery.id)
    fan_mode_id = Fan.AttributeDefs.fan_mode.id
    param_id = str(controller._mapper.attribute_parameter_uuid(discovery.id, 1, Fan.cluster_id, fan_mode_id))
    stored = await _param(repository, discovery.id, param_id)
    fan_mode = ZBParameter.model_validate(stored.model_dump(mode="json"))  # the stored round trip

    valid_values = fan_mode.valid_values
    assert valid_values is not None
    assert valid_values == {member.value: member.name for member in Fan.FanMode}
    # a reported value and the main off/on cycle both land on valid_values keys
    assert controller._mapper.normalize_zigbee_value(Fan.FanMode.On) in valid_values
    assert str(device.main_parameter) == param_id
    assert fan_mode.main_cycle == [Fan.FanMode.Off.value, Fan.FanMode.On.value]
    assert set(fan_mode.main_cycle or ()) <= set(valid_values)

    write_mock = cast(AsyncMock, zigpy.zcl.Cluster.write_attributes)
    write_mock.reset_mock()
    await controller.send_command(
        DeviceCommand(device_id=device.id, parameter_id=UUID(param_id), value=Fan.FanMode.On.value),
        device,
        fan_mode,
    )
    write_mock.assert_awaited_once_with({fan_mode_id: Fan.FanMode.On.value})


# Tuya TS0001 dry-contact relay: the simple descriptor lists Metering and ElectricalMeasurement,
# but the firmware implements neither. Metering answers UNSUPPORTED_ATTRIBUTE per attribute, while
# ElectricalMeasurement is rejected as a whole cluster (a Default Response with UNSUPPORTED_CLUSTER).
_TS0001_INPUT_CLUSTERS = [0x0000, 0x0003, 0x0004, 0x0005, OnOff.cluster_id, Metering.cluster_id]
_TS0001_INPUT_CLUSTERS += [ElectricalMeasurement.cluster_id, 0xE000, 0xE001]
_TS0001_OUTPUT_CLUSTERS = [0x000A, 0x0019]  # Time, Ota (client side)
_TS0001_UNSUPPORTED_STATUS = {
    Metering.cluster_id: ZCLStatus.UNSUPPORTED_ATTRIBUTE,
    ElectricalMeasurement.cluster_id: ZCLStatus.UNSUPPORTED_CLUSTER,
}


async def _ts0001_read_attributes(cluster: zigpy.zcl.Cluster, attributes: list[int], **_kwargs):
    if (status := _TS0001_UNSUPPORTED_STATUS.get(cluster.cluster_id)) is not None:
        return {}, dict.fromkeys(attributes, status)
    return {}, {}


async def test_ts0001_exposes_only_supported_clusters(zigbee, monkeypatch):
    monkeypatch.setattr(conftest, "MOCK_INPUT_CLUSTERS", _TS0001_INPUT_CLUSTERS)
    monkeypatch.setattr(conftest, "MOCK_OUTPUT_CLUSTERS", _TS0001_OUTPUT_CLUSTERS)
    controller, output, repository, _app = zigbee
    with patch.object(zigpy.zcl.Cluster, "read_attributes", new=_ts0001_read_attributes):
        discovery = await _pair(zigbee)
    device = await _device(repository, discovery.id)
    async with repository.session() as repo:
        parameters = (await repo.state(physical_id=discovery.id, as_=ZBDeviceState)).parameters
    clusters = {p.integration_data.cluster_id for p in parameters}

    # unimplemented clusters expose nothing, client-side (output) clusters have no attributes to read,
    # and the attribute-less Tuya clusters 0xE000/0xE001 (no quirk applied here) add nothing either
    assert clusters == {0x0000, 0x0003, 0x0004, 0x0005, OnOff.cluster_id}

    # the relay itself stays exposed and controllable
    mapper = controller._mapper
    on_off_id = str(mapper.attribute_parameter_uuid(discovery.id, 1, OnOff.cluster_id, OnOff.AttributeDefs.on_off.id))
    toggle_id = str(mapper.command_parameter_uuid(discovery.id, 1, OnOff.cluster_id, OnOff.ServerCommandDefs.toggle.id))
    assert {on_off_id, toggle_id} <= {str(p.id) for p in parameters}
    toggle = await _param(repository, discovery.id, toggle_id)
    await controller.send_command(
        DeviceCommand(device_id=device.id, parameter_id=UUID(toggle_id), value=None), device, toggle
    )


async def test_an_unanswered_optional_cluster_read_is_a_warning_not_an_error(zigbee, monkeypatch, caplog):
    monkeypatch.setattr(conftest, "MOCK_INPUT_CLUSTERS", _TS0001_INPUT_CLUSTERS)
    monkeypatch.setattr(conftest, "MOCK_OUTPUT_CLUSTERS", _TS0001_OUTPUT_CLUSTERS)
    _controller, output, _repository, _app = zigbee
    metering_reads = 0

    async def read_attributes(cluster: zigpy.zcl.Cluster, attributes: list[int], **kwargs):
        nonlocal metering_reads
        if cluster.cluster_id == Metering.cluster_id:
            metering_reads += 1
            raise TimeoutError  # the relay never answers Metering
        return await _ts0001_read_attributes(cluster, attributes, **kwargs)

    with patch.object(zigpy.zcl.Cluster, "read_attributes", new=read_attributes), caplog.at_level("DEBUG"):
        caplog.clear()
        await _pair(zigbee)
    timeouts = [r for r in caplog.records if "read_attributes" in r.getMessage() and "Metering" in r.getMessage()]
    assert timeouts and all(r.levelname == "WARNING" for r in timeouts)
    assert metering_reads == 1  # one request, not one per chunk


async def test_a_failed_background_task_is_logged_not_left_unretrieved(zigbee, caplog):
    controller, _output, _repository, _app = zigbee

    async def fail():
        raise RuntimeError("boom")

    task = controller._create_task(fail())
    await asyncio.gather(task, return_exceptions=True)
    await asyncio.sleep(0)
    assert task._log_traceback is False  # retrieved: asyncio won't log "Task exception was never retrieved"
    assert any("boom" in r.getMessage() and r.levelname == "ERROR" for r in caplog.records)


@pytest_asyncio.fixture
async def running(zigpy_apps, tmp_path, monkeypatch):
    """Zigbee run by the runtime on a pinned radio, which it reopens without waiting."""
    monkeypatch.setattr(ZigBeeController, "RECONNECT_DELAYS", (0, 0, 0))
    controller, pinned = ZigBeeController(build_test_platform()), Pinned(conftest.RADIO)
    output = RecordingControllerOutput()
    runtime = Runtime(tmp_path, [pinned, controller], platform=controller.platform, controller_output=output)
    await runtime.start()
    await wait_for(lambda: runtime.status(controller).state == PeripheralState.RUNNING)
    yield controller, runtime, pinned, output
    await runtime.stop()


async def test_a_lost_radio_is_reopened_in_place(running, zigpy_apps):
    controller, runtime, _pinned, output = running
    controller.connection_lost(ConnectionResetError("the service in front of it restarted"))

    await wait_for(lambda: len(zigpy_apps) == 2 and controller._application is zigpy_apps[1])
    assert runtime.status(controller).state == PeripheralState.RUNNING
    assert not output.error_log
    await wait_for(lambda: controller._reconnecting is None)


async def test_a_call_while_the_radio_reconnects_says_so(zigbee, monkeypatch):
    controller, _output, _repo, _app = zigbee
    monkeypatch.setattr(ZigBeeController, "RECONNECT_DELAYS", (10,))
    controller.connection_lost(ConnectionResetError("the service in front of it restarted"))
    await wait_for(lambda: controller._application is None)
    with pytest.raises(IntegrationUnavailableError, match="The Zigbee radio is reconnecting"):
        await controller.start_pairing_window(60)


async def test_a_lost_radios_devices_are_unavailable_until_it_is_reopened(zigbee, monkeypatch):
    controller, output, _repo, _app = zigbee
    monkeypatch.setattr(ZigBeeController, "RECONNECT_DELAYS", (0,))
    discovery = await _pair(zigbee)
    await wait_for(lambda: discovery.id in output.connected_devices)
    output.connected_devices.clear()
    is_back = asyncio.Event()

    async def startup(app, *, auto_form: bool = False):  # the radio answers again, and its devices with it
        await is_back.wait()
        conftest._make_mock_zb_device(app).last_seen = time.time()

    monkeypatch.setattr(conftest._MockZigpyApp, "startup", startup)
    controller.connection_lost(ConnectionResetError("the service in front of it restarted"))
    await wait_for(lambda: output.lost_devices == [discovery.id])
    assert output.connected_devices == []
    is_back.set()
    await wait_for(lambda: output.connected_devices == [discovery.id])


async def test_a_radio_that_drops_soon_after_each_reopen_fails_zigbee(zigbee, zigpy_apps, monkeypatch):
    controller, output, _repo, _app = zigbee
    monkeypatch.setattr(ZigBeeController, "RECONNECT_DELAYS", (0, 0))
    for opened in (2, 3):  # a flaky hub or cable: the radio answers, then drops again a moment later
        controller.connection_lost(ConnectionResetError("dropped"))
        await wait_for(lambda opened=opened: len(zigpy_apps) == opened and controller._application is zigpy_apps[-1])
    assert not output.error_log
    controller.connection_lost(ConnectionResetError("dropped"))
    await wait_for(lambda: bool(output.error_log))
    assert [error.is_still_running for error in output.errors.values()] == [False]
    assert len(zigpy_apps) == 3


async def test_a_radio_that_held_after_its_reopen_has_every_try_again(zigbee, zigpy_apps, monkeypatch):
    controller, output, _repo, _app = zigbee
    monkeypatch.setattr(ZigBeeController, "RECONNECT_DELAYS", (0,))
    monkeypatch.setattr(ZigBeeController, "STABLE_RUN", 0)  # each reopen held long enough
    for opened in (2, 3, 4):
        controller.connection_lost(ConnectionResetError("dropped"))
        await wait_for(lambda opened=opened: len(zigpy_apps) == opened and controller._application is zigpy_apps[-1])
    assert not output.error_log


async def test_a_radio_that_stays_lost_fails_zigbee(running):
    controller, runtime, _pinned, output = running
    with _NO_RADIO as new:
        controller.connection_lost(ConnectionResetError("gone"))
        await wait_for(lambda: runtime.status(controller).kind == StatusKind.RETRYING)
    assert runtime.status(controller).detail.startswith("Lost the connection to the Zigbee radio.")
    assert new.await_count == len(ZigBeeController.RECONNECT_DELAYS)
    assert [error.is_still_running for error in output.errors.values()] == [False]


async def test_an_unplugged_radio_only_parks_zigbee(running, monkeypatch):
    controller, runtime, pinned, output = running
    monkeypatch.setattr(ZigBeeController, "RECONNECT_DELAYS", (1,))
    with _NO_RADIO:
        controller.connection_lost(ConnectionResetError("unplugged"))  # zigpy at once, the USB scanner a poll later
        await pinned.unpin("zigbee")
        await wait_for(lambda: runtime.status(controller).kind == StatusKind.NEEDS_UNBOUND)
        await asyncio.sleep(0.1)
    assert not output.error_log
    await pinned.pin(conftest.RADIO)
    await wait_for(lambda: runtime.status(controller).state == PeripheralState.RUNNING)


async def test_a_radio_lost_while_zigbee_starts_is_reopened_once_it_started(zigpy_apps, monkeypatch):
    async def startup(app, *, auto_form: bool = False):
        conftest._make_mock_zb_device(app)  # a device the Hub doesn't know: the start interviews it

    async def initialize(zbdevice):  # the radio goes while the start goes through the network's devices
        if len(zigpy_apps) == 1:
            zbdevice.application.connection_lost(ConnectionResetError("lost"))
        await asyncio.sleep(0.05)

    monkeypatch.setattr(conftest._MockZigpyApp, "startup", startup)
    monkeypatch.setattr(zigpy.device.Device, "initialize", initialize)
    controller = ZigBeeController(build_test_platform())
    controller.output = output = RecordingControllerOutput()
    controller.peripherals = Peripherals({"zigbee": conftest.RADIO})
    await controller.start()
    try:
        assert controller._application is zigpy_apps[0]  # the start went on with it
        await wait_for(lambda: len(zigpy_apps) == 2 and controller._application is zigpy_apps[1])
        assert not output.error_log
    finally:
        await controller.stop()


async def test_a_radio_lost_again_while_it_reopens_is_reopened_afresh(zigbee, zigpy_apps, monkeypatch):
    controller, output, _repo, _app = zigbee
    monkeypatch.setattr(ZigBeeController, "RECONNECT_DELAYS", (0, 0))

    async def startup(app, *, auto_form: bool = False):
        if len(zigpy_apps) == 2:  # the first reopen never gets through
            await asyncio.Event().wait()

    monkeypatch.setattr(conftest._MockZigpyApp, "startup", startup)
    controller.connection_lost(ConnectionResetError("lost"))
    await wait_for(lambda: len(zigpy_apps) == 2)
    reopening = controller._reconnecting
    controller.connection_lost(ConnectionResetError("lost again"))
    await wait_for(lambda: len(zigpy_apps) == 3 and controller._application is zigpy_apps[2])
    assert reopening is not None and reopening.cancelled()
    assert not output.error_log


async def test_a_radio_lost_while_zigbee_stops_isnt_reopened(zigbee, zigpy_apps, monkeypatch):
    controller, _output, _repo, app = zigbee
    monkeypatch.setattr(ZigBeeController, "RECONNECT_DELAYS", (0,))

    async def interview():  # cut short by the stop, as the radio goes
        try:
            await asyncio.Event().wait()
        finally:
            app.connection_lost(ConnectionResetError("lost while stopping"))

    controller._create_task(interview())
    await asyncio.sleep(0)
    await controller.stop()
    await asyncio.sleep(0.05)
    assert controller._application is None
    assert len(zigpy_apps) == 1


async def test_stopping_is_not_reported_as_a_lost_radio(zigbee):
    controller, output, _repo, app = zigbee

    async def shutdown(*_, **__):  # as with bellows: closing the radio reports the connection lost
        app.connection_lost(ConnectionResetError("closed"))

    app.shutdown = shutdown
    await controller.stop()
    await asyncio.sleep(0.05)
    assert not output.errors
    assert controller._reconnecting is None


async def test_a_stop_cut_short_while_closing_the_radio_lets_go_of_it(zigbee):
    controller, output, _repo, app = zigbee
    await _discover(controller, output)

    async def shutdown(**_):  # a vanished radio's I/O never returns
        await asyncio.Event().wait()

    app.shutdown = shutdown
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.1):  # as the runtime abandons a stop after its STOP_TIMEOUT
            await controller.stop()
    del app.shutdown  # the fixture's own stop() returns
    assert controller._application is None
    assert not controller.discoveries


async def test_a_start_that_cant_open_the_radio_stops_cleanly():
    controller = ZigBeeController(build_test_platform())
    controller.peripherals = Peripherals({"zigbee": conftest.RADIO})
    with _NO_RADIO, pytest.raises(OSError):
        await controller.start()
    await controller.stop()  # as the runtime does after a failed start


async def test_a_restart_that_cant_open_the_radio_leaves_the_last_one_closed(zigbee):
    controller, _output, _repo, app = zigbee
    await controller.stop()
    app.shutdown = shutdown = AsyncMock()
    with _NO_RADIO, pytest.raises(OSError):
        await controller.start()
    await controller.stop()
    shutdown.assert_not_awaited()


@pytest.mark.parametrize(
    ("params", "device"),
    [
        ({}, {}),
        ({"baud": 460800, "flow_control": True}, {CONF_DEVICE_BAUDRATE: 460800, CONF_DEVICE_FLOW_CONTROL: "hardware"}),
        ({"baud": 38400, "flow_control": False}, {CONF_DEVICE_BAUDRATE: 38400, CONF_DEVICE_FLOW_CONTROL: None}),
    ],
)
async def test_the_radio_opens_with_its_endpoints_serial_settings(zigpy_apps, params, device):
    controller = ZigBeeController(build_test_platform())
    controller.peripherals = Peripherals({"zigbee": replace(conftest.RADIO, params=params)})
    await controller.start()
    try:
        (app,) = zigpy_apps
        assert app.given_config and app.given_config[CONF_DEVICE] == {CONF_DEVICE_PATH: conftest.RADIO.url, **device}
    finally:
        await controller.stop()


class _Radio(conftest._MockZigpyApp):
    """A radio started by zigpy's own new() and startup(), with its database: it refuses to connect, or hangs while
    zigpy starts the network."""

    startup = zigpy.application.ControllerApplication.startup
    shutdown = zigpy.application.ControllerApplication.shutdown
    hangs = False
    is_connected = False

    async def connect(self, *_):
        if not self.hangs:
            raise OSError("radio refused")
        self.is_connected = True

    async def disconnect(self, *_):
        self.is_connected = False

    async def load_network_info(self, *, load_devices=False):
        await asyncio.Event().wait()


@pytest.fixture
async def radios():
    """The radios the controller opens, in order; any left open is closed after the test."""
    opened: list[_Radio] = []

    class Radio(_Radio):
        def __init__(self, config: dict[str, Any]):
            super().__init__(config)
            opened.append(self)

    with patch("majordom_zigbee.controller.application_class", return_value=Radio):
        yield opened
    for radio in opened:
        if radio._dblistener is not None and radio._dblistener.running:
            await radio._dblistener.shutdown()  # its thread would keep the test process alive


async def test_a_start_the_radio_refuses_leaves_nothing_open_once_stopped(radios):
    controller = ZigBeeController(build_test_platform())
    controller.peripherals = Peripherals({"zigbee": conftest.RADIO})
    with pytest.raises(OSError):
        await controller.start()
    await controller.stop()
    (radio,) = radios
    assert radio._dblistener is not None and not radio._dblistener.running


async def test_a_start_cut_short_leaves_nothing_open_once_stopped(radios, monkeypatch):
    monkeypatch.setattr(_Radio, "hangs", True)
    controller = ZigBeeController(build_test_platform())
    controller.peripherals = Peripherals({"zigbee": conftest.RADIO})
    start = asyncio.create_task(controller.start())
    await wait_for(lambda: bool(radios) and radios[0].is_connected)
    start.cancel()  # the start timeout, or the user restarting or disabling Zigbee meanwhile
    await asyncio.gather(start, return_exceptions=True)
    await controller.stop()
    (radio,) = radios
    assert not radio.is_connected
    assert radio._dblistener is not None and not radio._dblistener.running


async def test_a_stop_while_the_reconnect_closes_the_lost_radio_still_closes_its_database(radios, monkeypatch):
    monkeypatch.setattr(ZigBeeController, "RECONNECT_DELAYS", (0,))
    closing = asyncio.Event()

    async def startup(app, *, auto_form: bool = False):
        app.state.network_info = app_state.NetworkInfo(
            channel=t.uint8_t(15),
            pan_id=t.PanId(0x1234),
            extended_pan_id=t.ExtendedPanId.convert(conftest.EXTENDED_PAN_ID),
        )

    async def disconnect(*_):  # closing a port that just vanished takes a while
        closing.set()
        await asyncio.sleep(0.2)

    monkeypatch.setattr(_Radio, "startup", startup)
    monkeypatch.setattr(_Radio, "disconnect", disconnect)
    controller = ZigBeeController(build_test_platform())
    controller.output = RecordingControllerOutput()
    controller.peripherals = Peripherals({"zigbee": conftest.RADIO})
    await controller.start()
    (lost,) = radios
    assert lost._dblistener
    database = lost._dblistener._db  # aiosqlite's thread, no daemon: left open, the process can't exit
    lost.connection_lost(ConnectionResetError("unplugged"))  # zigpy at once
    await closing.wait()  # the reconnect closes the lost radio
    await controller.stop()  # the USB scanner noticed the unplug a poll later
    await wait_for(lambda: not database.is_alive())


async def test_the_quirks_load_off_the_event_loop(zigpy_apps, monkeypatch):
    monkeypatch.setattr(majordom_zigbee.controller, "_quirks_loaded", False)
    on_the_loop: list[bool] = []
    # Seconds of imports (3 s on a Mac): on the loop they would stall the Hub's API and every other integration
    monkeypatch.setattr(
        zhaquirks, "setup", lambda: on_the_loop.append(threading.current_thread() is threading.main_thread())
    )
    controller = ZigBeeController(build_test_platform())
    controller.peripherals = Peripherals({"zigbee": conftest.RADIO})
    await controller.start()
    await controller.stop()
    assert on_the_loop == [False]


def test_the_package_exports_its_controller_and_usb_driver():
    driver, controller = majordom_zigbee.peripherals(build_test_platform())
    assert isinstance(driver, ZigpyDriver) and isinstance(controller, ZigBeeController)


def _backup() -> zigpy.backups.NetworkBackup:
    """Another coordinator's network: what ZHA downloads and Z2M keeps (coordinator_backup.json)."""
    return zigpy.backups.NetworkBackup(
        network_info=app_state.NetworkInfo(
            extended_pan_id=t.ExtendedPanId.convert("11:22:33:44:55:66:77:88"),
            pan_id=t.PanId(0x4321),
            nwk_update_id=t.uint8_t(0),
            nwk_manager_id=t.NWK(0x0000),
            channel=t.uint8_t(15),
            channel_mask=t.Channels(t.Channels.CHANNEL_15),
            security_level=t.uint8_t(5),
            network_key=app_state.Key(key=t.KeyData(range(16)), tx_counter=t.uint32_t(1234), seq=t.uint8_t(0)),
            tc_link_key=app_state.Key(key=t.KeyData(b"ZigBeeAlliance09"), partner_ieee=conftest.NCP_IEEE),
            key_table=[],
            children=[],
            nwk_addresses={},
            stack_specific={},
        ),
        node_info=app_state.NodeInfo(
            nwk=t.NWK(0x0000),
            ieee=t.EUI64.convert("00:11:22:33:44:55:66:77"),
            logical_type=zdo_t.LogicalType.Coordinator,
        ),
    )


@pytest.mark.parametrize("as_", ["as_dict", "as_open_coordinator_json"], ids=["zha", "z2m"])
async def test_a_network_is_taken_over_from_another_coordinator_s_backup(zigbee, zigpy_apps, monkeypatch, as_):
    controller, _output, _repo, app = zigbee
    written: list[app_state.NetworkInfo] = []

    async def write_network_info(app, *, network_info, node_info):
        written.append(network_info)

    monkeypatch.setattr(conftest._MockZigpyApp, "write_network_info", write_network_info)
    backup = _backup()

    source = ImportSource.of(json.dumps(getattr(backup, as_)(), default=str).encode())
    offer = await controller.import_inspect(source)
    assert offer.suggested_mode is ImportMode.REPLACE
    report = await controller.import_data(source, offer.parts, ImportMode.REPLACE)
    assert report.applied == offer.parts and not report.skipped

    [network] = written  # its devices go on working: same keys and PAN IDs, frame counters ahead of the old ones
    assert (network.pan_id, network.extended_pan_id, network.network_key.key) == (
        backup.network_info.pan_id,
        backup.network_info.extended_pan_id,
        backup.network_info.network_key.key,
    )
    assert network.network_key.tx_counter > backup.network_info.network_key.tx_counter
    assert len(zigpy_apps) == 2 and controller._application is zigpy_apps[1]  # started afresh on it


@pytest.mark.parametrize("backup", [b"not json", b"{}", b'{"metadata": {"format": "zigpy/open-coordinator-backup"}}'])
async def test_a_backup_that_isn_t_a_coordinator_s_is_refused(zigbee, backup):
    controller, *_ = zigbee
    with pytest.raises(ValueError):
        await controller.import_inspect(ImportSource.of(backup))


async def test_a_radio_service_restores_the_backup_on_its_own_link(zigbee, zigpy_apps, monkeypatch):
    controller, *_ = zigbee
    received: list[bytes] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        received.append(await reader.read())
        writer.write(b"ok\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    radio = Endpoint("zigbee", "ezsp", "socket://127.0.0.1:9999", params={"control": f"127.0.0.1:{port}"})
    controller.peripherals = Peripherals({"zigbee": radio})
    backup = _backup()

    async with server:
        await controller.import_data(
            ImportSource.of(json.dumps(backup.as_dict(), default=str).encode()), [_NETWORK_PART], ImportMode.REPLACE
        )

    [request] = received  # not written over the EZSP bridge, which loses frames: the service does it on the pty
    command, payload = request.split(b"\n", 1)
    assert command == b"restore"
    assert zigpy.backups.NetworkBackup.from_dict(json.loads(payload)) == backup
    assert len(zigpy_apps) == 2 and controller._application is zigpy_apps[1]


async def test_a_radio_service_that_fails_the_restore_says_so_and_the_radio_runs_again(zigbee, zigpy_apps):
    controller, *_ = zigbee

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        await reader.read()
        writer.write(b"form failed\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    radio = Endpoint("zigbee", "ezsp", "socket://127.0.0.1:9999", params={"control": f"127.0.0.1:{port}"})
    controller.peripherals = Peripherals({"zigbee": radio})
    source = ImportSource.of(json.dumps(_backup().as_dict(), default=str).encode())

    async with server:
        with pytest.raises(ConnectionError, match="form failed"):
            await controller.import_data(source, [_NETWORK_PART], ImportMode.REPLACE)

    assert len(zigpy_apps) == 2 and controller._application is zigpy_apps[1]


_NETWORK_PART = ImportPart("network", "Zigbee network")


async def test_a_network_is_only_replaced_never_amended(zigbee):
    controller, *_ = zigbee
    source = ImportSource.of(json.dumps(_backup().as_dict(), default=str).encode())
    report = await controller.import_data(source, [_NETWORK_PART, ImportPart("device", "Lamp")], ImportMode.AMEND)
    assert not report.applied and set(report.skipped) == {_NETWORK_PART, ImportPart("device", "Lamp")}


async def test_after_a_factory_reset_the_coordinator_forms_a_new_network_once(zigpy_apps, monkeypatch):
    # an EZSP stick keeps its network in its flash: the Hub before the reset held its key
    calls: list[str] = []

    async def record(app, name: str, *args, **kwargs):
        calls.append(name)

    for name in ("connect", "reset_network_info", "disconnect"):
        monkeypatch.setattr(conftest._MockZigpyApp, name, functools.partialmethod(record, name))
    monkeypatch.setattr(conftest._MockZigpyApp, "startup", lambda app, *, auto_form=False: record(app, "startup"))
    controller = ZigBeeController(replace(build_test_platform(), factory_reset=True))
    controller.output = RecordingControllerOutput()
    controller.peripherals = Peripherals({"zigbee": conftest.RADIO})

    await controller.start()
    await controller.stop()
    await controller.start()  # restarts keep the network it formed
    await controller.stop()

    assert calls == ["connect", "reset_network_info", "disconnect", "startup", "startup"]


async def test_after_a_factory_reset_a_radio_service_forms_the_new_network_on_its_own_link(zigpy_apps, monkeypatch):
    # a multi-PAN radio: the network calls time out over its EZSP bridge, the service forms on the radio's link
    calls: list[str] = []
    commands: list[bytes] = []

    async def record(app, name: str, *args, **kwargs):
        calls.append(name)

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        commands.append(await reader.read())
        writer.write(b"ok\n")
        await writer.drain()
        writer.close()

    for name in ("connect", "reset_network_info", "disconnect"):
        monkeypatch.setattr(conftest._MockZigpyApp, name, functools.partialmethod(record, name))
    monkeypatch.setattr(conftest._MockZigpyApp, "startup", lambda app, *, auto_form=False: record(app, "startup"))
    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    control = f"127.0.0.1:{server.sockets[0].getsockname()[1]}"
    controller = ZigBeeController(replace(build_test_platform(), factory_reset=True))
    controller.output = RecordingControllerOutput()
    controller.peripherals = Peripherals({"zigbee": replace(conftest.RADIO, params={"control": control})})

    async with server:
        await controller.start()
        await controller.stop()
        await controller.start()  # restarts keep the network it formed
        await controller.stop()

    assert commands == [b"form\n"] and calls == ["startup", "startup"]


MULTIPAN = Endpoint("zigbee", "ezsp", "/dev/null", params={"multipan": True})  # one channel for Zigbee and Thread


def _thread(channel: int) -> str:
    return f"0e080000000000010000000300{channel:04x}0208dead00beef00cafe"


async def _on_thread(zigpy_apps, monkeypatch, *, origin: str = "imported", link: Endpoint = MULTIPAN, device=False):
    """Zigbee started on channel 15 next to the hub's Thread network on 20; the channels it moved to recorded."""
    moves: list[int] = []

    async def move(app, channel: int, **_):
        moves.append(channel)

    async def startup(app, *, auto_form: bool = False):
        if device:
            conftest._make_mock_zb_device(app)

    adopted = AsyncMock()
    monkeypatch.setattr(conftest._MockZigpyApp, "move_network_to_channel", move)
    monkeypatch.setattr(conftest._MockZigpyApp, "startup", startup)
    monkeypatch.setattr(zigpy.device.Device, "initialize", AsyncMock())
    platform = replace(
        build_test_platform(), thread_dataset=_thread(20), thread_origin=origin, adopt_thread_network=adopted
    )
    controller = ZigBeeController(platform)
    controller.output = output = RecordingControllerOutput()
    controller.peripherals = Peripherals({"zigbee": link})
    await controller.start()
    return controller, output, moves, adopted


async def test_zigbee_forms_on_the_channel_of_an_imported_thread_network(zigpy_apps, monkeypatch):
    controller, output, moves, _ = await _on_thread(zigpy_apps, monkeypatch)
    try:
        assert zigpy_apps[0].given_config[CONF_NWK][CONF_NWK_CHANNEL] == 20  # zigpy reads it when it forms
        assert moves == [20]  # one formed already, with no devices yet, moves along
        assert not output.errors
    finally:
        await controller.stop()


@pytest.mark.parametrize(("origin", "link"), [("own", MULTIPAN), ("imported", conftest.RADIO)])
async def test_zigbee_keeps_its_channel_beside_thread_that_follows_it_or_another_radio(
    zigpy_apps, monkeypatch, origin, link
):
    controller, output, moves, _ = await _on_thread(zigpy_apps, monkeypatch, origin=origin, link=link)
    try:
        assert CONF_NWK_CHANNEL not in zigpy_apps[0].given_config[CONF_NWK]
        assert (moves, output.errors) == ([], {})
    finally:
        await controller.stop()


async def test_zigbee_with_devices_on_another_channel_asks_which_network_moves(zigpy_apps, monkeypatch):
    controller, output, moves, _ = await _on_thread(zigpy_apps, monkeypatch, device=True)
    try:
        [error] = output.errors.values()
        assert [action.id for action in error.actions] == ["move-thread", "move-zigbee"]
        assert moves == []

        await controller.perform_error_action(error.id, "move-zigbee")  # sleepy devices may need a wake or re-pair

        assert moves == [20]
        assert not output.errors
    finally:
        await controller.stop()


async def test_moving_thread_has_the_hub_adopt_its_network(zigpy_apps, monkeypatch):
    controller, output, moves, adopted = await _on_thread(zigpy_apps, monkeypatch, device=True)
    try:
        [error] = output.errors.values()

        await controller.perform_error_action(error.id, "move-thread")  # its border routers move it to Zigbee's

        adopted.assert_awaited_once()
        assert (moves, output.errors) == ([], {})
        with pytest.raises(LookupError):
            await controller.perform_error_action(error.id, "move-everything")
    finally:
        await controller.stop()
