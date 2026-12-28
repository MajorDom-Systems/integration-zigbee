"""What everyday devices show and how their changes reach the Hub, from the clusters their descriptors list."""

import asyncio
from typing import cast
from unittest.mock import AsyncMock
from uuid import UUID

import conftest
import pytest
import zigpy.types as t
import zigpy.zcl
from conftest import wait_for
from majordom_integration_sdk.schemas.command import DeviceCommand
from majordom_integration_sdk.schemas.parameter import (
    ParameterDataType,
    ParameterRole,
    ParameterState,
    ParameterVisibility,
)
from test_controller import _pair
from zhaquirks import LocalDataCluster
from zhaquirks.xiaomi.aqara.motion_ac02 import LocalMotionCluster
from zigpy.profiles import zha
from zigpy.zcl.clusters.closures import DoorLock, WindowCovering
from zigpy.zcl.clusters.general import LevelControl, OnOff
from zigpy.zcl.clusters.measurement import OccupancySensing, TemperatureMeasurement
from zigpy.zcl.clusters.security import IasZone
from zigpy.zcl.foundation import Direction, GeneralCommand, ZCLHeader

from majordom_zigbee.mapper import ZigBeeMapper
from majordom_zigbee.model import ZBDevice, ZBDeviceState, ZBParameter

_read_attributes = zigpy.zcl.Cluster.read_attributes  # before the fixture mocks it

_LAMP = [0, 3, 4, 5, 6, 8, 0x1000, 0xFC57]  # IKEA TRADFRI bulb


def _is(monkeypatch, *, inputs: list[int], outputs=(), device_type: int = 0x0101, model=None):
    monkeypatch.setattr(conftest, "MOCK_INPUT_CLUSTERS", inputs)
    monkeypatch.setattr(conftest, "MOCK_OUTPUT_CLUSTERS", list(outputs))
    monkeypatch.setattr(conftest, "MOCK_DEVICE_TYPE", device_type)
    monkeypatch.setattr(conftest, "MOCK_MODEL", model)
    # A quirk's own clusters answer by themselves: no value yet is "unsupported"
    monkeypatch.setattr(LocalDataCluster, "read_attributes", _read_attributes, raising=False)


async def _state(repository) -> ZBDeviceState:
    async with repository.session() as repo:
        return await repo.state(physical_id=UUID(conftest.DEVICE_ID), as_=ZBDeviceState)


def _shown(state: ZBDeviceState) -> dict[str, ParameterState]:
    return {p.name: p for p in state.parameters if p.visibility is ParameterVisibility.user}


def _receive(app, cluster_id: int, payload: bytes, command_id: int = GeneralCommand.Report_Attributes, general=True):
    """A message as it comes from the radio."""
    device = app.get_device(conftest.MOCK_IEEE)
    header = ZCLHeader.general if general else ZCLHeader.cluster
    hdr = header(tsn=1, command_id=command_id, direction=Direction.Server_to_Client)
    device.packet_received(
        t.ZigbeePacket(
            profile_id=zha.PROFILE_ID,
            cluster_id=cluster_id,
            src_ep=1,
            dst_ep=1,
            src=t.AddrModeAddress(addr_mode=t.AddrMode.NWK, address=device.nwk),  # ty: ignore[invalid-argument-type]
            dst=t.AddrModeAddress(addr_mode=t.AddrMode.NWK, address=t.NWK(0)),  # ty: ignore[invalid-argument-type]
            data=t.SerializableBytes(hdr.serialize() + payload),
        )
    )


async def _send(controller, repository, name: str, value) -> AsyncMock:
    state = await _state(repository)
    parameter = ZBParameter.model_validate(_shown(state)[name].model_dump())
    sent = cast(AsyncMock, zigpy.zcl.Cluster.command)
    sent.reset_mock()
    command = DeviceCommand(device_id=state.id, parameter_id=parameter.id, value=value)
    await controller.send_command(command, ZBDevice.model_validate(state.model_dump()), parameter)
    return sent


async def _values_reported(output, state: ZBDeviceState, count: int = 1) -> dict[str, object]:
    await wait_for(lambda: len(output.events) >= count)
    names = {p.id: p.name for p in state.parameters}
    return {names[event.parameter_id]: event.value for event in output.events if event.parameter_id in names}


async def test_a_lamp_is_two_controls(zigbee, monkeypatch):
    _is(monkeypatch, inputs=_LAMP, outputs=[0x19])
    controller, _output, repository, _app = zigbee
    await _pair(zigbee)
    state = await _state(repository)
    shown = _shown(state)
    assert {name: p.role for name, p in shown.items()} == {
        "on_off": ParameterRole.control,
        "current_level": ParameterRole.control,
    }
    assert (shown["current_level"].min_value, shown["current_level"].max_value) == (1, 254)
    assert state.main_parameter == shown["on_off"].id
    # 0xFC57 manages the lamp's network: its commands are nobody's settings
    manufacturer = [p for p in state.parameters if p.integration_data.cluster_id == 0xFC57]
    assert {p.visibility for p in manufacturer} <= {ParameterVisibility.system}

    for value, command_id in ((True, 0x01), (False, 0x00)):
        (await _send(controller, repository, "on_off", value)).assert_awaited_once_with(command_id)
    (await _send(controller, repository, "current_level", 100)).assert_awaited_once_with(
        0x04, level=100, transition_time=0
    )


async def test_a_change_the_device_reports_reaches_the_hub(zigbee, monkeypatch):
    """A wall switch, or the lamp after a command: a report off the radio, not a call into zigpy's cache."""
    _is(monkeypatch, inputs=_LAMP)
    _controller, output, repository, app = zigbee
    await _pair(zigbee)
    output.events.clear()
    _receive(app, OnOff.cluster_id, b"\x00\x00\x10\x01")
    assert await _values_reported(output, await _state(repository)) == {"on_off": True}


async def test_a_paired_device_is_asked_to_report(zigbee, monkeypatch):
    _is(monkeypatch, inputs=_LAMP)
    await _pair(zigbee)
    configured = cast(AsyncMock, zigpy.zcl.Cluster.configure_reporting_multiple)
    await wait_for(lambda: configured.await_count == 2)
    configs = [item for call in configured.await_args_list for item in call.args[0].items()]
    reported = {attribute.name: config for attribute, config in configs}
    assert set(reported) == {"on_off", "current_level"}
    assert reported["on_off"].min_interval == 0  # at once
    assert cast(AsyncMock, zigpy.zcl.Cluster.bind).await_count == 2


async def test_a_contact_sensor_shows_its_state_and_no_buttons(zigbee, monkeypatch):
    model = ("LUMI", "lumi.sensor_magnet.aq2")
    _is(monkeypatch, inputs=[0, 3, 6, 0xFFFF], outputs=[0, 4, 0xFFFF], device_type=0x5F01, model=model)
    _controller, output, repository, app = zigbee
    await _pair(zigbee)
    state = await _state(repository)
    shown = _shown(state)
    assert {name: p.role for name, p in shown.items()} == {
        "door_open": ParameterRole.sensor,
        "battery_percentage_remaining": ParameterRole.sensor,
    }
    assert state.main_parameter is None
    output.events.clear()
    _receive(app, OnOff.cluster_id, b"\x00\x00\x10\x01")
    assert await _values_reported(output, state) == {"door_open": True}
    assert cast(AsyncMock, zigpy.zcl.Cluster.bind).await_count == 0  # its quirk: it reports by itself


async def test_a_motion_sensor_shows_motion_light_and_battery(zigbee, monkeypatch):
    model = ("LUMI", "lumi.motion.ac02")
    _is(monkeypatch, inputs=[0, 1, 3, 0xFCC0], outputs=[3, 0x19, 0xFCC0], device_type=0x0107, model=model)
    _controller, output, repository, app = zigbee
    await _pair(zigbee)
    state = await _state(repository)
    shown = _shown(state)
    # motion ends 30 s after the last message, occupancy after 10 minutes, as in Home Assistant
    assert set(shown) == {"motion", "occupancy", "measured_value", "battery_percentage_remaining"}
    assert shown["motion"].data_type is shown["occupancy"].data_type is ParameterDataType.bool
    monkeypatch.setattr(LocalMotionCluster, "reset_s", 0.05)
    output.events.clear()
    _receive(app, 0xFCC0, b"\x12\x01\x23" + (65536 + 40).to_bytes(4, "little"))
    reported = await _values_reported(output, state, count=3)
    assert {event.parameter_id for event in output.events} <= {p.id for p in state.parameters}
    assert reported["occupancy"] is reported["motion"] is True
    assert reported["measured_value"] == 40
    await wait_for(lambda: len(output.events) > 3)
    motion = [e.value for e in output.events if e.parameter_id == shown["motion"].id]
    assert motion == [True, False]


async def test_an_ias_zone_is_enrolled_and_its_alarm_reaches_the_hub(zigbee, monkeypatch):
    _is(monkeypatch, inputs=[0, 1, IasZone.cluster_id], device_type=0x0402)
    _controller, output, repository, app = zigbee
    written = cast(AsyncMock, zigpy.zcl.Cluster.write_attributes)

    async def read_attributes(cluster, attributes, **_):
        return {IasZone.AttributeDefs.zone_type.id: IasZone.ZoneType.Water_Sensor}, {}

    monkeypatch.setattr(IasZone, "read_attributes", read_attributes)
    await _pair(zigbee)
    await wait_for(lambda: written.await_count > 0)
    written.assert_awaited_with({IasZone.AttributeDefs.cie_addr.id: conftest.NCP_IEEE})
    state = await _state(repository)
    assert _shown(state)["leak"].data_type is ParameterDataType.bool
    output.events.clear()
    _receive(app, IasZone.cluster_id, b"\x21\x00\x00\x00\x00\x00", command_id=0x00, general=False)
    assert await _values_reported(output, state) == {"leak": True}


async def test_a_remote_has_no_on_off_reading(zigbee, monkeypatch):
    _is(monkeypatch, inputs=[0, 1], outputs=[OnOff.cluster_id], device_type=zha.DeviceType.REMOTE_CONTROL)
    *_, repository, _app = zigbee
    await _pair(zigbee)
    assert "on_off" not in _shown(await _state(repository))


@pytest.mark.parametrize(
    ("cluster", "attribute_id", "raw", "value"),
    [
        (0x0402, 0x0000, 2150, 21.5),  # temperature
        (0x0405, 0x0000, 4550, 45.5),  # humidity
        (0x0001, 0x0021, 200, 100),  # battery, in half percent
        (0x0400, 0x0000, 10001, 10),  # illuminance, logarithmic
        (0x0406, 0x0000, 1, True),  # occupancy, a bitmap
        (0x0500, 0x0002, 0x20, False),  # zone status: only supervision, no alarm
        (0x0006, 0x0000, t.Bool.true, True),
    ],
)
def test_a_value_is_in_its_parameters_unit(cluster, attribute_id, raw, value):
    mapper = ZigBeeMapper(device_uuid=lambda _: UUID(int=0), parameter_uuid=lambda _, __: UUID(int=0))
    assert mapper.attribute_value(cluster, attribute_id, raw) == value


async def test_a_reading_and_its_bounds_share_a_unit(zigbee, monkeypatch):
    _is(monkeypatch, inputs=[TemperatureMeasurement.cluster_id], device_type=0x0302)
    *_, repository, _app = zigbee

    async def read_attributes(cluster, attributes, **_):
        return {0x0000: 2150, 0x0001: -4000, 0x0002: 12500}, {}

    monkeypatch.setattr(zigpy.zcl.Cluster, "read_attributes", read_attributes)
    monkeypatch.setattr(zigpy.zcl.Cluster, "get", lambda _, i, default=None: {1: -4000, 2: 12500}.get(i, default))
    await _pair(zigbee)
    temperature = _shown(await _state(repository))["measured_value"]
    assert (temperature.min_value, temperature.value, temperature.max_value) == (-40, 21.5, 125)


@pytest.mark.parametrize(
    ("cluster", "name", "cycle"),
    [
        (OnOff, "on_off", [False, True]),
        (WindowCovering, "current_position_lift_percentage", [0, 100]),
        (DoorLock, "lock_state", [1, 2]),
    ],
)
async def test_a_tap_changes_the_state_it_shows(zigbee, monkeypatch, cluster, name, cycle):
    _is(monkeypatch, inputs=[cluster.cluster_id])
    controller, _output, repository, _app = zigbee
    await _pair(zigbee)
    state = await _state(repository)
    main = _shown(state)[name]
    assert state.main_parameter == main.id
    assert main.can_be_main_parameter and main.main_cycle == cycle
    sent = {(await _send(controller, repository, name, value)).await_args_list[0].args for value in cycle}
    assert sent == {(0x00,), (0x01,)}


async def test_a_fetch_replaces_a_main_parameter_that_got_hidden(zigbee, monkeypatch):
    _is(monkeypatch, inputs=_LAMP)
    controller, _output, repository, _app = zigbee
    await _pair(zigbee)
    state = await _state(repository)
    async with repository.session() as repo:  # as paired before on_off became the main parameter
        device = await repo.get(physical_id=state.physical_id, as_=ZBDevice)
        device.main_parameter = UUID(conftest.PARAM_COMMAND_ID)
        await repo.save(device)
    await controller.fetch(device)
    async with repository.session() as repo:
        stored = await repo.get(physical_id=state.physical_id, as_=ZBDevice)
    assert stored.main_parameter == _shown(state)["on_off"].id


async def test_what_a_known_device_has_needs_no_warning(zigbee, monkeypatch, caplog):
    _is(monkeypatch, inputs=_LAMP)
    await _pair(zigbee)
    assert not [r for r in caplog.records if "uncurated" in r.getMessage()]


async def test_reports_stop_with_the_subscription(zigbee, monkeypatch):
    _is(monkeypatch, inputs=[OnOff.cluster_id, LevelControl.cluster_id, OccupancySensing.cluster_id])
    controller, output, _repository, app = zigbee
    discovery = await _pair(zigbee)
    for _, listener in controller._subscriptions[discovery.id]:
        listener.remove()
    output.events.clear()
    _receive(app, OnOff.cluster_id, b"\x00\x00\x10\x01")
    await asyncio.sleep(0.05)
    assert output.events == []
