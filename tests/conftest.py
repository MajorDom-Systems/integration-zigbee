"""Unit tests for the Zigbee controller.

Drive `ZigBeeController` directly — via the SDK's test platform, against an in-memory
zigpy stub (no radio, no DB). The Hub keeps the e2e (mocked-radio) coverage and the
real-hardware tests.
"""

import asyncio
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import UUID

import pytest
import pytest_asyncio
import zigpy.application
import zigpy.device
import zigpy.endpoint
import zigpy.profiles
import zigpy.state as app_state
import zigpy.types as t
import zigpy.zdo.types as zdo_t
from majordom_integration_sdk import Endpoint, Peripherals
from majordom_integration_sdk.repository import DeviceRepositoryMemory
from majordom_integration_sdk.testing import RecordingControllerOutput, build_test_platform

from majordom_zigbee import ZigBeeController

# IEEE 00:11:22:33:44:55:66:77 -> discovery_id 915c8f1c-444b-5659-a997-7d59b59527d3
MOCK_IEEE = t.EUI64.convert("00:11:22:33:44:55:66:77")
MOCK_NWK = t.NWK(0x1234)
NCP_IEEE = t.EUI64.convert("aa:11:22:bb:33:44:be:ef")
EXTENDED_PAN_ID = "dd:dd:dd:dd:dd:dd:dd:dd"  # of the network the radio runs, on channel 15 with PAN ID 0x1234

DEVICE_ID = "915c8f1c-444b-5659-a997-7d59b59527d3"
PARAM_COMMAND_ID = "4142c1f6-8696-5acf-a547-e46daf222444"  # toggle command_1/6/2
PARAM_ATTRIBUTE_ID = "ca4b246f-9f31-52ec-9628-1a6dbac4a989"  # on_time attribute_1/6/16385 (Read|Write)
MOCK_INPUT_CLUSTERS: list[int] = [6, 8]  # OnOff, LevelControl; tests may monkeypatch it
MOCK_OUTPUT_CLUSTERS: list[int] = []  # client-side clusters; tests may monkeypatch it
MOCK_MODEL: tuple[str, str] | None = None  # manufacturer and model, for a quirk; tests may monkeypatch it
MOCK_DEVICE_TYPE: int = zigpy.profiles.zha.DeviceType.ON_OFF_LIGHT
RADIO = Endpoint("zigbee", "ezsp", "/dev/null")  # pinned backend: no probing of /dev/null


async def wait_for(predicate: Callable[[], bool], timeout: float = 3.0):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.02)


def _make_mock_zb_device(app: zigpy.application.ControllerApplication) -> zigpy.device.Device:
    dev = app.add_device(nwk=MOCK_NWK, ieee=MOCK_IEEE)
    dev.node_desc = zdo_t.NodeDescriptor(
        logical_type=zdo_t.LogicalType.Router,
        complex_descriptor_available=0,
        user_descriptor_available=0,
        reserved=0,
        aps_flags=0,
        frequency_band=zdo_t.NodeDescriptor.FrequencyBand.Freq2400MHz,
        mac_capability_flags=zdo_t.NodeDescriptor.MACCapabilityFlags.AllocateAddress,
        manufacturer_code=4174,
        maximum_buffer_size=82,
        maximum_incoming_transfer_size=82,
        server_mask=0,
        maximum_outgoing_transfer_size=82,
        descriptor_capability_field=zdo_t.NodeDescriptor.DescriptorCapability.NONE,
    )
    ep = dev.add_endpoint(1)
    ep.status = zigpy.endpoint.Status.ZDO_INIT
    ep.profile_id = 260
    ep.device_type = MOCK_DEVICE_TYPE
    for cluster_id in MOCK_INPUT_CLUSTERS:
        ep.add_input_cluster(cluster_id)
    for cluster_id in MOCK_OUTPUT_CLUSTERS:
        ep.add_output_cluster(cluster_id)
    dev.status = zigpy.device.Status.ENDPOINTS_INIT
    if MOCK_MODEL is not None:
        dev.manufacturer, dev.model = MOCK_MODEL
        app.devices[dev.ieee] = dev = app._resolve_device(dev)
    return dev


class _MockZigpyApp(zigpy.application.ControllerApplication):
    """In-memory zigpy stub — no hardware, no DB."""

    _zb_controller = None  # set to the controller after start()
    given_config: dict[str, Any] | None = None  # what the controller started it with

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.tx_powers: list[float] = []  # what the radio was told to transmit with, in order

    async def _set_tx_power(self, tx_power: float):
        self.tx_powers.append(tx_power)
        return tx_power

    async def send_packet(self, *_):
        pass

    async def connect(self, *_):
        pass

    async def disconnect(self, *_):
        pass

    async def start_network(self, *_):
        pass

    async def force_remove(self, *_):
        pass

    async def add_endpoint(self, *_):
        pass

    async def permit_ncp(self, *_):
        pass

    async def write_network_info(self, *_):
        pass

    async def reset_network_info(self, *_):
        pass

    async def permit_with_link_key(self, *_):
        pass

    async def startup(self, *, auto_form: bool = False):
        pass

    async def shutdown(self, *, db: bool = True):
        pass

    async def load_network_info(self, *, load_devices=False):
        self.state.network_info.channel = 15

    async def permit(self, time_s=60, node=None):
        """Simulate a device joining — triggers device_joined + device_initialized."""
        if self._zb_controller is None:
            return
        dev = _make_mock_zb_device(self)
        self._zb_controller.device_joined(dev)
        await asyncio.sleep(0.05)
        self._zb_controller.device_initialized(dev)

    async def remove(self, ieee):
        if self.get_device(ieee):
            del self.devices[ieee]


@pytest.fixture
def zigpy_apps():
    """The in-memory zigpy stubs the controller starts, in order."""
    created: list[_MockZigpyApp] = []

    async def _new(config, *, device_resolver, **_):
        app = _MockZigpyApp({"database_path": None, "device": {"path": "/dev/null"}})
        app.state.node_info = app_state.NodeInfo(
            nwk=t.NWK(0x0000), ieee=NCP_IEEE, logical_type=zdo_t.LogicalType.Coordinator
        )
        app.state.network_info = app_state.NetworkInfo(
            channel=15, pan_id=t.PanId(0x1234), extended_pan_id=t.ExtendedPanId.convert(EXTENDED_PAN_ID)
        )
        app.given_config = config
        app.register_device_resolver(device_resolver)
        created.append(app)
        return app

    with (
        patch("bellows.zigbee.application.ControllerApplication.new", side_effect=_new),
        patch("zigpy.zcl.Cluster.read_attributes", new_callable=AsyncMock, return_value=({}, {})),
        patch("zigpy.zcl.Cluster.write_attributes", new_callable=AsyncMock, return_value=[{}, {}]),
        patch("zigpy.zcl.Cluster.bind", new_callable=AsyncMock),
        patch("zigpy.zcl.Cluster.configure_reporting_multiple", new_callable=AsyncMock),
        patch("zigpy.zcl.Cluster.command", new_callable=AsyncMock, return_value=None),
    ):
        yield created


@pytest_asyncio.fixture
async def zigbee(zigpy_apps):
    """Started ZigBeeController wired to an in-memory zigpy stub, plus the recording output
    and repository so tests can assert on both sides."""
    store: dict[UUID, dict[str, Any]] = {}  # what every integration's repository shares, each scoped to its own devices
    repository = DeviceRepositoryMemory(integration="zigbee", store=store)
    controller = ZigBeeController(build_test_platform(store=store))
    controller.output = output = RecordingControllerOutput()
    controller.peripherals = Peripherals({"zigbee": RADIO})
    await controller.start()
    zigpy_apps[0]._zb_controller = controller
    yield controller, output, repository, zigpy_apps[0]
    await controller.stop()
