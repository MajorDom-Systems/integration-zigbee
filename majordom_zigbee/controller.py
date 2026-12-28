import asyncio
import contextlib
import json
import logging
import math
import time
from collections.abc import Collection, Coroutine, Mapping
from enum import Enum
from typing import Any, ClassVar, cast, override
from uuid import UUID

import zigpy.backups
import zigpy.endpoint
import zigpy.zcl
from majordom_integration_sdk import (
    STABLE_RUN,
    AbstractController,
    CommandRejectedError,
    DeviceNotFoundError,
    DeviceUnreachableError,
    Endpoint,
    ErrorAction,
    ImportMode,
    ImportOffer,
    ImportPart,
    ImportReport,
    ImportSource,
    IntegrationError,
    IntegrationUnavailableError,
    InvalidCommandError,
    Need,
    Platform,
)
from majordom_integration_sdk import SettingsExtraField as Extra
from majordom_integration_sdk.schemas.command import DeviceCommand
from majordom_integration_sdk.schemas.device import (
    CredentialsType,
    DeviceCategory,
    Discovery,
    NonEmptyStr,
    ParameterState,
    ProvidedCredentials,
)
from majordom_integration_sdk.schemas.parameter import (
    ParameterDataType,
    ParameterRole,
    ParameterUnit,
    ParameterVisibility,
)
from pydantic import BaseModel, Field
from zha.quirks import DEVICE_REGISTRY, QUIRK_REGISTRY_ENTRY_ATTR
from zhaquirks import LocalDataCluster
from zigpy.application import ControllerApplication
from zigpy.config import (
    CONF_DATABASE,
    CONF_DEVICE,
    CONF_DEVICE_BAUDRATE,
    CONF_DEVICE_FLOW_CONTROL,
    CONF_DEVICE_PATH,
    CONF_NWK,
    CONF_NWK_CHANNEL,
    CONF_NWK_TX_POWER,
)
from zigpy.device import Device as ZPDevice  # ZP - ZigPy
from zigpy.exceptions import DeliveryError, ZigbeeException
from zigpy.profiles import zha
from zigpy.types import EUI64
from zigpy.zcl import ReportingConfig
from zigpy.zcl.clusters.general import Identify, OnOff
from zigpy.zcl.clusters.security import IasZone
from zigpy.zcl.foundation import Status as ZCLStatus
from zigpy.zcl.foundation import ZCLAttributeAccess, ZCLAttributeDef, ZCLCommandDef

from majordom_zigbee._serial import port_holder

from .listener import ZBAttributeUpdatedListener
from .mapper import ZigBeeMapper
from .model import (
    Parameter,
    ZBDevice,
    ZBDeviceIntegrationData,
    ZBDeviceState,
    ZBParameter,
    ZBParameterIntegrationData,
    ZBParameterState,
    ZBParameterType,
)
from .product import product_identity
from .radio import ZIGPY_DIALECTS, application_class
from .zigbee_spec import (
    ATTRIBUTE_RANGES,
    ATTRIBUTE_SCALE,
    BITMAP_READINGS,
    CATEGORIES,
    CATEGORIES_BY_CLUSTER,
    CATEGORIES_BY_ZONE_TYPE,
    EVERYDAY_COMMANDS,
    GREEN_POWER_CLUSTER,
    GREEN_POWER_ENDPOINT,
    ILLUMINANCE,
    MAIN_PARAMETER_BY_CLUSTER,
    MANUFACTURER_CLUSTERS,
    SYSTEM_CLUSTERS,
    SYSTEM_COMMANDS,
    TUYA_CLUSTER,
    USER_READINGS,
    WRITE_COMMANDS,
    ZONE_NAMES,
    ZONE_STATUS,
    ZONE_TYPE,
    MainParameterSpec,
    UxSpec,
    WriteCommand,
    classify_attribute,
    get_min_step,
    get_unit,
    is_security_key,
    resolve_metadata_bounds,
    unit_from_zha,
)
from .zigbee_spec_zha import ZHA_REMOTES, ZHA_REPORTING

log = logging.getLogger(__name__)

# ZCL read_attributes request max payload: 254 bytes (EZSP LVBytes limit)
# Header=3 bytes + 2 bytes/attr → theoretical max 125 attr IDs per request.
# In practice, reading too many attributes at once keeps the serial line busy
# long enough to trigger NCP ACK timeouts.
_MAX_ATTRS_PER_REQUEST = 25
# The Hub gives a fetch 30 s: a cluster not read by then is mapped from zigpy's cache, its value left to the Hub
_FETCH_BUDGET = 20
# One read request, zigpy's retries included: 3 tries of 2 s for a router, of 28 s for an end device whatever it's told
_READ_TIMEOUT = 7
_NETWORK = "network"  # the import part of a coordinator backup
_CONTROL_TIMEOUT = 330  # seconds a radio service may take to form or restore a network (it allows itself 300)


def _log_task_exception(task: asyncio.Task[Any]):
    """Retrieves a fire-and-forget task's exception, so asyncio doesn't report it as never retrieved."""
    if not task.cancelled() and (exc := task.exception()):
        log.error(f"background task {task.get_coro()!r} failed: {exc!r}", exc_info=exc)


# Delay between attribute read chunks to let bellows send ASH ACKs.
_INTER_CHUNK_DELAY = 0.05

_quirks_loaded = False

# A cluster the device lists but doesn't implement answers a read with a Default Response carrying
# UNSUPPORTED_CLUSTER, which zigpy fans out to every requested attribute.
_UNSUPPORTED_STATUSES = frozenset({ZCLStatus.UNSUPPORTED_ATTRIBUTE, ZCLStatus.UNSUPPORTED_CLUSTER})


# Home Assistant's (ZHA's) rule: a device not heard from for this long is unavailable until its next message
_CONSIDER_UNAVAILABLE_MAINS = 2 * 60 * 60
_CONSIDER_UNAVAILABLE_BATTERY = 6 * 60 * 60

_SETTING_ENTITY_TYPES = frozenset({"config", "diagnostic"})
_SENSOR_PLATFORMS = frozenset({"sensor", "binary_sensor"})


def _quirk_definition(zbdevice: ZPDevice) -> Any | None:
    """What the device's v2 quirk (QuirkBuilder) declares, if it has one."""
    entry = getattr(zbdevice, QUIRK_REGISTRY_ENTRY_ATTR, None)
    return getattr(entry and entry.zha_device_factory, "quirk_definition", None)


def quirk_ux_map(zbdevice: ZPDevice) -> dict[tuple[int, int, str], UxSpec]:
    """Per-attribute UX judgment carried by a v2 QuirkBuilder, keyed (endpoint_id, cluster_id,
    attribute_name). This is the runtime, device-specific tier of the classification ladder (above
    harvested zha, below our hand overrides). Empty for non-quirked / v1-only devices.

    entity_type (standard/config/diagnostic) -> visibility; entity_platform -> role; unit/
    device_class -> ParameterUnit. Only metadata entries that target a single attribute are used.
    """
    quirk_def = _quirk_definition(zbdevice)
    if quirk_def is None:
        return {}
    out: dict[tuple[int, int, str], UxSpec] = {}
    for meta in getattr(quirk_def, "entity_metadata", ()):
        attr_name = getattr(meta, "attribute_name", None)
        if not attr_name:
            continue  # command buttons / composite entities carry no single attribute
        entity_type = getattr(getattr(meta, "entity_type", None), "value", None)
        platform = getattr(getattr(meta, "entity_platform", None), "value", None)
        visibility = ParameterVisibility.setting if entity_type in _SETTING_ENTITY_TYPES else ParameterVisibility.user
        role = ParameterRole.sensor if platform in _SENSOR_PLATFORMS else ParameterRole.control
        unit = unit_from_zha(
            getattr(getattr(meta, "device_class", None), "value", getattr(meta, "device_class", None)),
            getattr(meta, "unit", None),
        )
        out[(meta.endpoint_id, meta.cluster_id, attr_name)] = UxSpec(visibility, role, unit)
    return out


async def _ensure_quirks_loaded():
    """Register zhaquirks into zigpy's process-global registry, once. Must run before the
    radio interviews devices so a joined device is presented in its quirked form —
    manufacturer clusters decoded into named/typed attributes and v2 entity metadata
    attached. setup() imports every zhaquirks module, so guard against repeat cost."""
    global _quirks_loaded
    if _quirks_loaded:
        return

    def setup():
        import zhaquirks

        zhaquirks.setup()

    await asyncio.to_thread(setup)  # seconds of imports, off the event loop the Hub shares (as Home Assistant does)
    _quirks_loaded = True
    log.debug("[QUIRKS] zhaquirks registered into zigpy registry")


def _category(zbdevice: ZPDevice) -> DeviceCategory | None:
    """What the device's interview tells of it; None when that isn't enough, so nothing wrong is claimed."""
    found: list[DeviceCategory] = []
    is_partly_known = has_unmapped_type = False
    for endpoint in zbdevice.non_zdo_endpoints:
        clusters = endpoint.in_clusters
        if TUYA_CLUSTER in clusters:
            is_partly_known = True
        elif (types := CATEGORIES.get(endpoint.profile_id)) is not None:
            if category := types.get(endpoint.device_type):
                found.append(category)
            else:
                has_unmapped_type = True
        if zone := clusters.get(IasZone.cluster_id):
            if category := CATEGORIES_BY_ZONE_TYPE.get(zone.get(IasZone.AttributeDefs.zone_type.id)):
                found.append(category)
            else:
                is_partly_known = True  # not read yet: it may be a door's contact
        found += [category for cluster, category in CATEGORIES_BY_CLUSTER.items() if cluster in clusters]
    category = DeviceCategory.main_of(found)
    if category == DeviceCategory.other and has_unmapped_type:  # a relay with a button is no mere button
        return None
    return None if is_partly_known and category != DeviceCategory.security else category


def _is_seen_lately(zbdevice: ZPDevice) -> bool:
    if zbdevice.last_seen is None:
        return False
    is_mains_powered = zbdevice.node_desc is not None and zbdevice.node_desc.is_mains_powered
    allowed = _CONSIDER_UNAVAILABLE_MAINS if is_mains_powered else _CONSIDER_UNAVAILABLE_BATTERY
    return time.time() - zbdevice.last_seen < allowed


def _zb_path(
    device: ZBDevice | None = None,
    zbdevice: ZPDevice | None = None,
    endpoint: zigpy.endpoint.Endpoint | None = None,
    cluster: zigpy.zcl.Cluster | None = None,
    attr_id: int | None = None,
    attr_ids: list[int] | None = None,
    error: Exception | None = None,
    attr_only: bool = False,
) -> str:
    parts: list[str] = []
    if device is not None:
        model = zbdevice.model if zbdevice is not None else None
        parts.append(f"device={device.physical_id}" + (f"({model})" if model else ""))
    if endpoint is not None:
        ep_type = getattr(endpoint.device_type, "name", None)
        parts.append(f"endpoint={endpoint.endpoint_id}" + (f"({ep_type})" if ep_type else ""))
    if cluster is not None and not attr_only:
        parts.append(f"cluster={cluster.cluster_id}({cluster.name})")
    if attr_id is not None:
        attr_name = getattr(cluster.attributes.get(attr_id) if cluster else None, "name", None)
        parts.append(f"attr={attr_id}" + (f"({attr_name})" if attr_name else ""))
    if error is not None:
        parts.append(f"error={type(error).__name__}{' details=' + str(error) if str(error) else ''}")
    if attr_ids is not None:
        attr_ids = sorted(attr_ids)
        names = [getattr(cluster.attributes.get(a) if cluster else None, "name", None) for a in attr_ids]
        long = len(names) > 1
        glue = ",\n\t" if long else " "
        parts.append(
            f"attrs={'\n\t' if long else ''}"
            f"{glue.join(f'{a}({n})' if n else str(a) for a, n in zip(attr_ids, names, strict=False))}"
        )
    return " ".join(parts)


def _server_clusters(endpoint: zigpy.endpoint.Endpoint) -> list[zigpy.zcl.Cluster]:
    """The endpoint's server (input) clusters the Hub sees: all but Green Power's proxy."""
    if endpoint.endpoint_id == GREEN_POWER_ENDPOINT:
        return []
    return [cluster for cluster in endpoint.in_clusters.values() if cluster.cluster_id != GREEN_POWER_CLUSTER]


def _state_clusters(endpoint: zigpy.endpoint.Endpoint) -> list[zigpy.zcl.Cluster]:
    """The clusters whose state the Hub sees: the server ones, and a contact or motion sensor's client on/off cluster,
    which holds what the sensor last told. Other output clusters' state lives on the remote."""
    clusters = _server_clusters(endpoint)
    on_off = endpoint.out_clusters.get(OnOff.cluster_id)
    is_remote = (endpoint.profile_id, endpoint.device_type) in ZHA_REMOTES
    if on_off is not None and OnOff.cluster_id not in endpoint.in_clusters and not is_remote:
        clusters.append(on_off)
    return clusters


def _is_absent(cluster: zigpy.zcl.Cluster, attribute_id: int) -> bool:
    """The device doesn't have the attribute. A quirk's own cluster calls everything unsupported that it has no value
    for yet: its readings come with the device's first message."""
    if isinstance(cluster, LocalDataCluster) and (cluster.cluster_id, attribute_id) in USER_READINGS:
        return False
    return cluster.is_attribute_unsupported(attribute_id)


def _device_config(link: Endpoint) -> dict[str, Any]:
    """zigpy's config of the bound radio: its path, and the serial settings its endpoint carries."""
    config: dict[str, Any] = {CONF_DEVICE_PATH: link.url}
    if (baud := link.params.get("baud")) is not None:
        config[CONF_DEVICE_BAUDRATE] = baud
    if (flow_control := link.params.get("flow_control")) is not None:
        config[CONF_DEVICE_FLOW_CONTROL] = "hardware" if flow_control else None  # RTS/CTS, as the radios' params mean
    return config


def _check_zcl_failures(
    failures: dict[int | None, ZCLStatus],
    cluster: zigpy.zcl.Cluster,
    log_prefix: str,
    *,
    device: "ZBDevice | None" = None,
    zbdevice: "ZPDevice | None" = None,
    endpoint: "zigpy.endpoint.Endpoint | None" = None,
    raise_errors: bool = True,
):
    """Handle ZCL-level failures from read_attributes or write_attributes.

    Registers unsupported attributes on the cluster and logs them at DEBUG.
    Raises CommandRejectedError for any other non-SUCCESS status.

    Pass failures as {attr_id: status} (read_attributes) or
    {record.attrid: record.status for record in result[0]} (write_attributes).
    A None key means a global device-level status (write_attributes global failure).
    """
    cluster_path = _zb_path(device, zbdevice, endpoint, cluster)
    unsupported = [
        attr_id for attr_id, status in failures.items() if attr_id is not None and status in _UNSUPPORTED_STATUSES
    ]
    errors = {
        attr_id: status
        for attr_id, status in failures.items()
        if status != ZCLStatus.SUCCESS and status not in _UNSUPPORTED_STATUSES
    }

    for attr_id in unsupported:
        # zigpy 2.0 resolves the id via find_attribute, which raises for ids the cluster
        # definition doesn't know (a device can report unsupported for a nonstandard id).
        with contextlib.suppress(KeyError, ValueError):
            cluster.add_unsupported_attribute(attr_id)
    if unsupported:
        names = [_zb_path(cluster=cluster, attr_id=a, attr_only=True) for a in unsupported]
        long = len(names) > 1
        log.debug(
            f"{log_prefix} unsupported attributes {cluster_path}: {'\n\t' if long else ''}{(',\n\t').join(names)}"
        )

    if not errors:
        return
    details = ",\n\t".join(
        f"{_zb_path(cluster=cluster, attr_id=attr_id, attr_only=True) if attr_id is not None else 'global'}"
        f"={getattr(status, 'name', status)}"  # ZCLStatus enum, or a raw int for unknown codes
        for attr_id, status in errors.items()
    )
    if raise_errors:
        raise CommandRejectedError(f"{log_prefix} ZCL failures:\n\t{details}")
    else:
        log.error(f"{log_prefix} ZCL failures:\n\t{details}")


def _read_backup(backup: bytes) -> zigpy.backups.NetworkBackup:
    """A coordinator's backup, Z2M's (open coordinator format) or ZHA's (zigpy's); ValueError for anything else."""
    try:
        obj = json.loads(backup)
        if obj.get("metadata", {}).get("format") == "zigpy/open-coordinator-backup":
            return zigpy.backups.NetworkBackup.from_open_coordinator_json(obj)
        return zigpy.backups.NetworkBackup.from_dict(obj)
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"Not a Zigbee coordinator backup: {error!r}") from None


async def _call_control(address: str, command: str, payload: bytes = b""):
    """Has a radio service run ``command`` on the radio's own link (``host:port`` of its endpoint's ``control``): the
    calls that form a network time out over its EZSP bridge."""
    host, port = address.rsplit(":", 1)
    reader, writer = await asyncio.open_connection(host, int(port))
    try:
        writer.write(command.encode() + b"\n" + payload)
        await writer.drain()
        writer.write_eof()
        answer = (await asyncio.wait_for(reader.read(), _CONTROL_TIMEOUT)).decode().strip()
    finally:
        writer.close()
    if answer != "ok":
        raise ConnectionError(f"The radio service failed to {command} the network: {answer or 'no answer'}")


class ZigBeeController(AbstractController[ZBDevice, ZBParameter, "ZigBeeController.Settings", ZBDeviceState]):
    """Bridges the Hub to Zigbee devices through a USB coordinator radio via zigpy.

    zigpy owns the Zigbee network, the ZCL, and device interviews; this controller adapts it
    to the Hub's AbstractController contract. Zigbee has no separate discovery step — a device
    is on the network the moment it joins the permit-join window. See readme.md.
    """

    class Settings(BaseModel):
        # The network the radio runs, filled in once it starts: moving it is a network takeover, not a setting
        channel: int | None = Field(None, title="Channel", json_schema_extra={Extra.read_only: True})
        pan_id: str | None = Field(None, title="PAN ID", json_schema_extra={Extra.read_only: True})
        extended_pan_id: str | None = Field(None, title="Extended PAN ID", json_schema_extra={Extra.read_only: True})
        tx_power: int | None = Field(  # zigpy's own range: it refuses to start outside it
            None, ge=-10, le=20, title="Transmit power, dBm", description="Empty uses the radio default."
        )

    needs = [Need("zigbee", ZIGPY_DIALECTS)]
    # Seconds before each try to reopen a lost radio; once the last one fails, Zigbee can't go on
    RECONNECT_DELAYS: ClassVar[tuple[float, ...]] = (1, 2, 5, 10, 30)
    # Seconds a reopened radio must hold for its next loss to have every try again (the runtime's stable-run time)
    STABLE_RUN: ClassVar[float] = STABLE_RUN

    _zigbee_device_path: str
    _zigbe_db: str
    _majordom_discoveries: dict[UUID, Discovery]  # discovery metadata surfaced to the Hub
    _awaiting_zb_discoveries: dict[UUID, ZPDevice]  # on the network, discovered, not yet paired in majordom
    _connected_devices: dict[UUID, ZPDevice]  # paired in majordom
    # (the ZPDevice values could be shrunk to just the IEEE address to save memory, if needed.)

    _mapper: ZigBeeMapper
    _tasks: set[asyncio.Task[Any]]

    def __init__(self, platform: Platform, *, settings: Settings | None = None):
        super().__init__(platform, settings=settings)
        # Mapper is wired with the framework's UUID generators so every Zigbee id is namespaced
        # consistently under the integration and device (see ZigBeeMapper).
        self._mapper = ZigBeeMapper(self.device_uuid, self.parameter_uuid)
        self._majordom_discoveries: dict[UUID, Discovery] = {}
        self._awaiting_zb_discoveries: dict[UUID, ZPDevice] = {}
        self._connected_devices: dict[UUID, ZPDevice] = {}
        self._availability: dict[UUID, bool] = {}  # physical_id -> last signalled availability
        self._subscriptions: dict[UUID, list[tuple[zigpy.zcl.Cluster, ZBAttributeUpdatedListener]]] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._application: ControllerApplication | None = None  # while started
        self._radio_lock = asyncio.Lock()  # held while the radio opens, and through a reconnect: close, waits, reopens
        self._reconnecting: asyncio.Task[None] | None = None
        self._reopens = 0  # tries since the radio last held: drops in a row add up
        self._opened_at = 0.0  # monotonic, when the radio last opened

    # -------------------------------------------------------------------------
    # AbstractController interface
    # -------------------------------------------------------------------------

    name = "ZigBee"

    @property
    def discoveries(self) -> dict[UUID, Discovery]:
        return self._majordom_discoveries

    @property
    @override
    def device_type(self) -> type[ZBDevice]:
        return ZBDevice

    @property
    @override
    def parameter_type(self) -> type[ZBParameter]:
        return ZBParameter

    @property
    @override
    def device_state_type(self) -> type[ZBDeviceState]:
        return ZBDeviceState

    # -------------------------------------------------------------------------
    # Lifecycle
    # -------------------------------------------------------------------------

    async def start(self):
        self._reopens = 0
        async with self._radio_lock:
            await self._open()

    async def stop(self):
        log.debug("[STOP] shutting down")
        while reconnecting := self._reconnecting:  # the radio it opened may report a loss as it is cancelled
            self._reconnecting = None
            reconnecting.cancel()
            await asyncio.gather(reconnecting, return_exceptions=True)
        await self._close()

    @override
    async def settings_did_change(self, before: Settings) -> bool:
        """A new transmit power is told to the running radio; clearing it needs a restart for the radio's default.

        The network's own fields are read-only: the runtime refuses a change to them.
        """
        tx_power = self.settings.tx_power
        if tx_power == before.tx_power:
            return True
        if tx_power is None or self._application is None:
            return False
        await self._application.set_tx_power(tx_power)
        return True

    @override
    async def import_inspect(self, source: ImportSource) -> ImportOffer:
        """A ZHA or Z2M coordinator backup offers its network; its devices come back with it, rejoining on their own."""
        info = _read_backup(source.data).network_info
        label = f"Zigbee network 0x{int(info.pan_id):04X} on channel {info.channel}"
        return ImportOffer([ImportPart(_NETWORK, label)], suggested_mode=ImportMode.REPLACE)

    @override
    async def import_data(self, source: ImportSource, parts: Collection[ImportPart], mode: ImportMode) -> ImportReport:
        """Take over another coordinator's network: its keys, PAN IDs and frame counters (zigpy moves them ahead) onto
        this radio, which starts afresh on it. A radio holds one network, so it only replaces."""
        skipped = {part: "not in a Zigbee backup" for part in parts if part.kind != _NETWORK}
        network_parts = [part for part in parts if part.kind == _NETWORK]
        if mode is not ImportMode.REPLACE:
            return ImportReport(skipped=skipped | dict.fromkeys(network_parts, "a radio holds one network: replace it"))
        if not network_parts:
            return ImportReport(skipped=skipped)
        network = _read_backup(source.data)
        control = self.peripherals.endpoint("zigbee").params.get("control")
        async with self._radio_lock:
            assert self._application is not None, "started"
            log.info(f"[RESTORE] taking over the network 0x{int(network.network_info.pan_id):04X}")
            if control is None:
                await self._application.backups.restore_backup(network)
            await self._close()
            try:
                if control is not None:
                    await _call_control(control, "restore", json.dumps(network.as_dict(), default=str).encode())
            finally:  # on the network it had, when the service could not restore
                await self._open()
        return ImportReport(applied=network_parts, skipped=skipped)

    async def _forget_network(self):
        """Leave the network the coordinator keeps in its own memory after a factory reset: its key went with the Hub's
        data. The start forms a new one."""
        assert self._application is not None, "created, not started"
        log.info("[START] the Hub was factory reset: the coordinator leaves its network")
        if (control := self.peripherals.endpoint("zigbee").params.get("control")) is not None:
            await _call_control(control, "form")  # its network calls time out over the EZSP bridge
        else:
            await self._application.connect()
            try:
                await self._application.reset_network_info()
            finally:
                await self._application.disconnect()
        self.platform.network_forgotten(self)

    async def _open(self):
        """Starts zigpy on the bound radio and takes over the devices on its network."""
        link = self.peripherals.endpoint("zigbee")
        tx_power = self.settings.tx_power
        self._zigbee_device_path = link.url
        self._zigbe_db = str(self.platform.documents_folder(self) / "zigbee.db")
        log.debug(f"[START] port={self._zigbee_device_path}  db={self._zigbe_db}")
        config: dict[str, Any] = {
            CONF_DEVICE: _device_config(link),
            CONF_DATABASE: self._zigbe_db,
            CONF_NWK: {} if tx_power is None else {CONF_NWK_TX_POWER: tx_power},
        }
        if (thread_channel := self._thread_channel()) is not None:
            config[CONF_NWK][CONF_NWK_CHANNEL] = thread_channel  # where it forms

        # Register per-device quirks before the radio starts interviewing devices.
        await _ensure_quirks_loaded()

        # Start the zigpy application of the radio library the bound dialect names.
        application_cls = application_class(link.dialect)
        # Kept before it starts the radio: stop() then closes what a failed or cut short start opened
        self._application = await application_cls.new(
            config=config, start_radio=False, device_resolver=DEVICE_REGISTRY.resolve
        )
        try:
            if self.platform.forgets_network(self):
                await self._forget_network()
            await self._application.startup(auto_form=True)
        except Exception as e:
            if "locked" in str(e).lower() or "permission" in str(e).lower():
                holder = port_holder(self._zigbee_device_path)
                msg = f"{self._zigbee_device_path} is locked"
                if holder:
                    msg += f" by: {holder}"
                raise PermissionError(msg) from e
            raise
        self._application.add_listener(self)
        self._opened_at = time.monotonic()
        log.debug(f"[READY] connected to {self._zigbee_device_path}")
        network = self._application.state.network_info
        self.settings.channel, self.settings.pan_id = int(network.channel), f"0x{int(network.pan_id):04X}"
        await self._share_channel_with_thread()
        self.settings.extended_pan_id = str(network.extended_pan_id)

        self._availability.clear()  # report every device's availability afresh
        async with self.platform.device_repository(self) as device_repo:
            # Subscribe to attribute updates and add the device to _connected_devices
            # if the Zigbee device is in the majordom database, otherwise start a discovery cycle.
            for zbdevice in self._application.devices.values():
                if zbdevice.nwk == 0x0000:
                    continue
                physical_id = self._mapper.device_uuid_from_ieee(zbdevice.ieee)
                if await device_repo.get(physical_id=physical_id, as_=ZBDevice):
                    self._connected_devices[physical_id] = zbdevice
                    await self._subscribe(physical_id, zbdevice)
                    log.debug(f"[KNOWN] ieee={zbdevice.ieee}  nwk=0x{zbdevice.nwk:04X}")
                else:
                    self._create_task(self._disconnect_unpaired_discovery(physical_id, zbdevice.ieee))
                    log.debug(
                        f"[UNKNOWN] ieee={zbdevice.ieee}  nwk=0x{zbdevice.nwk:04X} — "
                        "not in DB, starting disconnect timer"
                    )
                    await zbdevice.initialize()  # never raises: zigpy reports a failure as device_init_failure

            # Any device in our DB that isn't on the network anymore stays unavailable: the Hub marked it so on stop.
            for device in await device_repo.get_all(as_=ZBDevice):
                ieee = self._mapper.convert_str_to_eui64(device.integration_data.ieee)
                if ieee in self._application.devices:
                    continue
                self._availability[device.physical_id] = False  # baseline for mid-session transitions
        # the Hub marked them unavailable when Zigbee stopped
        for physical_id, zbdevice in list(self._connected_devices.items()):
            if _is_seen_lately(zbdevice):
                await self._set_availability(physical_id, True)
            else:
                self._availability[physical_id] = False  # left or died: until its next message

    async def _close(self):
        """Lets go of the radio and of what was found on it."""
        # Let go first: the runtime abandons a stop stuck on a vanished radio, cancelling it inside shutdown()
        application, self._application = self._application, None
        if application:
            application.remove_listener(self)  # its shutdown closes the radio: no connection is lost
        for task in self._tasks:
            task.cancel()
        self._majordom_discoveries.clear()
        self._awaiting_zb_discoveries.clear()
        self._connected_devices.clear()
        self._subscriptions.clear()
        if application:
            # Shielded: a stop cancelling the reconnect while it closes a lost radio would leave zigpy's database open,
            # whose thread then keeps the process from exiting
            await asyncio.shield(application.shutdown())
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    # -------------------------------------------------------------------------
    # Hub -> device operations
    # -------------------------------------------------------------------------

    async def start_pairing_window(self, duration_sec: int, credentials: ProvidedCredentials | None = None):
        if not self._application:
            raise self._not_started()
        log.debug(f"[PERMIT-JOIN] opening for {duration_sec}s")
        await self._application.permit(duration_sec)

    async def stop_pairing_window(self):
        if not self._application:
            raise self._not_started()
        log.debug("[PERMIT-JOIN] closing")
        await self._application.permit(0)

    async def pair_device(
        self, discovery: Discovery, draft: ZBDeviceState, credentials: ProvidedCredentials | None
    ) -> ZBDeviceState:  # Break down into submethods
        device = draft
        zbdevice = self._awaiting_zb_discoveries[discovery.id]
        device.physical_id = self._mapper.device_uuid_from_ieee(zbdevice.ieee)
        await self.check_device_id(device.physical_id, device)
        # Still offered until the Hub saves it (it fetches it then): joined, the node needs nothing undone, and a
        # failed or unsaved pairing is retried from the same discovery (the node leaves after the join timeout)
        device.integration_data = ZBDeviceIntegrationData(ieee=self._mapper.convert_eui64_to_str(zbdevice.ieee))
        # Manufacturer-provided, read-only description — the ZCL model string.
        device.description = zbdevice.model or None
        device.product = product_identity(zbdevice)
        # The Hub saves the draft, tells the app the device is connected and then fetches it
        device.available = True
        self._availability[device.physical_id] = True
        return device

    async def unpair(self, device: ZBDevice):
        if not self._application:
            raise self._not_started()
        if not device.integration_data.ieee:
            return  # a record that never got its node
        log.debug(f"[UNPAIR] ieee={device.integration_data.ieee}")
        physical_id = self._mapper.device_uuid_from_ieee(
            self._mapper.convert_str_to_eui64(device.integration_data.ieee)
        )
        # Still offered: the Hub's rollback of an unsaved pairing. The joined node needs no undo and stays the
        # discovery the Hub retries from (the unpaired timer removes it if nobody does)
        if physical_id not in self._majordom_discoveries:
            try:
                await self._application.remove(self._mapper.convert_str_to_eui64(device.integration_data.ieee))
            except (TimeoutError, ZigbeeException) as e:
                raise DeviceUnreachableError(f"Device {device.integration_data.ieee} did not answer: {e}") from e
        for _, listener in self._subscriptions.pop(physical_id, []):
            listener.remove()
        self._connected_devices.pop(physical_id, None)
        self._availability.pop(physical_id, None)
        if physical_id not in self._majordom_discoveries:
            self._awaiting_zb_discoveries.pop(physical_id, None)

    async def identify(self, device: ZBDevice, seconds: int = 5):
        if not self._application:
            raise self._not_started()

        ieee = self._mapper.convert_str_to_eui64(device.integration_data.ieee)

        if not (zbdevice := self._application.devices.get(ieee)):
            raise DeviceNotFoundError(f"Device {ieee} not found in ZigBee network")
        if not zbdevice.is_initialized:
            raise DeviceNotFoundError(f"Device {ieee} is not initialized")

        clusters = [
            cluster
            for endpoint in zbdevice.non_zdo_endpoints
            if (cluster := endpoint.in_clusters.get(Identify.cluster_id))
        ]
        if not clusters:
            raise InvalidCommandError(f"{device.name or 'This device'} can't identify itself")
        try:
            async with asyncio.timeout(_READ_TIMEOUT):  # zigpy would wait minutes for a sleeping device
                for cluster in clusters:
                    await cluster.identify(seconds)
        except (DeliveryError, TimeoutError) as e:
            raise DeviceUnreachableError(f"Device {device.integration_data.ieee} didn't answer: {e}") from e

    async def fetch(self, device: ZBDevice) -> ZBDeviceState | None:
        if not self._application:
            raise self._not_started()

        ieee = self._mapper.convert_str_to_eui64(device.integration_data.ieee)

        if not (zbdevice := self._application.devices.get(ieee)):
            raise DeviceNotFoundError(f"Device {ieee} not found in ZigBee network")
        # The Hub saved it (it fetches only then): paired now, no longer offered
        self._connected_devices[device.physical_id] = zbdevice
        self._awaiting_zb_discoveries.pop(device.physical_id, None)
        self._majordom_discoveries.pop(device.physical_id, None)
        if not zbdevice.is_initialized:
            log.debug(f"[FETCH] device={device.physical_id} is still being interviewed, skipping")
            return None
        if not self._is_subscribed(
            device.physical_id, zbdevice
        ):  # zigpy rebuilt its clusters (a re-interview, a quirk)
            await self._subscribe(device.physical_id, zbdevice)
        # Beside the reads, as a battery device stays awake only shortly after it joined
        self._create_task(self._configure_reports(zbdevice))
        log.debug(f"[FETCH] start device={device.physical_id}({zbdevice.model})")
        t0 = asyncio.get_event_loop().time()
        state = ZBDeviceState.model_validate({**device.model_dump(), "parameters": []})
        state.product = product_identity(zbdevice)  # devices paired before it was known get it too
        answered = await self._read_state(state, zbdevice, deadline=t0 + _FETCH_BUDGET)
        await self._replace_unusable_main_parameter(device, state)
        duration = asyncio.get_event_loop().time() - t0
        if not answered:  # its parameters as the interview found them, whether it answers as it was
            log.debug(f"[FETCH] device={device.physical_id}({zbdevice.model}) did not answer")
            return state
        log.debug(f"[FETCH] done device={device.physical_id}({zbdevice.model}) duration={duration:.2f}s")
        state.available = True
        return state

    async def _read_state(self, device: ZBDeviceState, zbdevice: ZPDevice, deadline: float) -> bool:
        """Maps the node's parameters into ``device`` with the values it read by ``deadline`` (loop time), the rest
        from zigpy's cache. False when it answered nothing."""
        parameters: list[ParameterState[ZBParameterIntegrationData]] = list()
        answered = False
        # An end device that left a read unanswered is asleep: the next reads would wait out their timeouts too
        asleep = False
        is_end_device = zbdevice.node_desc is None or zbdevice.node_desc.is_end_device  # zigpy's own test
        # v2 QuirkBuilder entity judgment for this device (empty for non-quirked devices).
        quirk_ux = quirk_ux_map(zbdevice)
        for endpoint in zbdevice.non_zdo_endpoints:
            for cluster in _state_clusters(endpoint):
                # Probe before mapping: a simple descriptor often lists clusters the firmware
                # doesn't implement (e.g. Tuya relays with Metering/ElectricalMeasurement). The
                # read marks unsupported attributes, so only what the device has gets exposed.
                attr_values = None
                if cluster.is_client:  # its state is the device's own report, there's nothing to ask
                    attr_values = {}
                elif asleep or asyncio.get_running_loop().time() >= deadline:
                    reason = "asleep" if asleep else "out of time"
                    log.debug(f"[FETCH] not read, {reason}: {_zb_path(endpoint=endpoint, cluster=cluster)}")
                else:
                    attr_values = await self._read_cluster_attributes(
                        device,
                        zbdevice,
                        endpoint,
                        cluster,
                        self._readable_attribute_ids(cluster),
                        log_prefix="[FETCH]",
                        timeout=2,
                        deadline=deadline,
                    )
                    asleep = attr_values is None and is_end_device
                answered = answered or (attr_values is not None and not cluster.is_client)
                attr_values = attr_values or {}
                if self._is_unimplemented(cluster):
                    log.debug(f"[FETCH] skipping unimplemented {_zb_path(endpoint=endpoint, cluster=cluster)}")
                    continue
                for attribute_id, attribute in cluster.attributes.items():
                    if _is_absent(cluster, attribute_id) or is_security_key(attribute):
                        continue
                    if cluster.is_client and attribute_id != OnOff.AttributeDefs.on_off.id:
                        continue

                    key = (cluster.cluster_id, attribute_id)
                    # unanswered: the last value zigpy cached
                    value = self._mapper.attribute_value(*key, attr_values.get(attribute_id, cluster.get(attribute_id)))

                    # Classification via the priority ladder (see the zigbee README): our hand
                    # overrides > v2 quirk metadata > harvested zha judgment > fallback heuristic
                    # (which warns). Metadata and manufacturer-on-system-cluster attrs are hidden.
                    spec, source = classify_attribute(
                        cluster.cluster_id,
                        attribute_id,
                        attribute.name,
                        writable=bool(attribute.access & ZCLAttributeAccess.Write),
                        reportable=bool(attribute.access & ZCLAttributeAccess.Report),
                        quirk_ux=quirk_ux.get((endpoint.endpoint_id, cluster.cluster_id, attribute.name)),
                    )
                    visibility = spec.visibility
                    role = (
                        spec.role
                        if spec.role is not None
                        else self._mapper.parse_zigbee_attribute_access(attribute.access)
                    )
                    if cluster.is_client:
                        role = ParameterRole.sensor
                    if source.startswith("fallback"):
                        log.warning(
                            "[FETCH] uncurated attribute "
                            f"{_zb_path(device, zbdevice, endpoint, cluster, attribute_id)} -> "
                            f"{visibility.value} ({source}); add to OUR_ATTRIBUTE_UX or refresh the zha harvest"
                        )

                    data_type = self._mapper.parse_zigbee_data_type(attribute.zcl_type)
                    min_value = None
                    max_value = None
                    # Annotated so the untyped-enum comprehension below (member.name is Unknown)
                    # matches Parameter.valid_values' declared type.
                    valid_values: dict[int | float | str, str] | None = None
                    min_step = get_min_step(cluster.cluster_id, attribute_id)
                    # Our spec tables win; the harvested/quirk unit fills gaps get_unit() leaves plain.
                    unit = get_unit(cluster.cluster_id, attribute_id)
                    if unit is ParameterUnit.plain and spec.unit is not None:
                        unit = spec.unit

                    if hasattr(attribute.type, "min_value"):
                        min_value = attribute.type.min_value
                    if hasattr(attribute.type, "max_value"):
                        max_value = attribute.type.max_value
                    min_value, max_value = ATTRIBUTE_RANGES.get(key, (min_value, max_value))

                    # Metadata priority 1: the device's own limit attributes (runtime values) win
                    # over the wire-type default. cluster.get returns the cached sibling value.
                    min_value, max_value, missing_bounds = resolve_metadata_bounds(
                        cluster.cluster_id, attribute_id, cluster.get, min_value, max_value
                    )
                    for missing_attr in missing_bounds:
                        log.debug(
                            "[FETCH] metadata source "
                            f"{_zb_path(cluster=cluster, attr_id=missing_attr, attr_only=True)} not reported for "
                            f"{_zb_path(cluster=cluster, attr_id=attribute_id, attr_only=True)} — "
                            "quirk or unsupported; using wire-type default"
                        )

                    if key in BITMAP_READINGS:
                        data_type, min_value, max_value = ParameterDataType.bool, None, None
                    elif key in ATTRIBUTE_SCALE or key == ILLUMINANCE:
                        data_type = ParameterDataType.decimal
                        min_value, max_value = (self._mapper.attribute_value(*key, v) for v in (min_value, max_value))

                    if issubclass(attribute.type, Enum) and data_type != ParameterDataType.bool:
                        valid_values = {member.value: member.name for member in attribute.type}

                    parameters.append(
                        ZBParameterState(
                            id=self._mapper.attribute_parameter_uuid(
                                device.physical_id, endpoint.endpoint_id, cluster.cluster_id, attribute_id
                            ),
                            name=self._attribute_name(cluster, attribute, attr_values),
                            data_type=data_type,
                            visibility=visibility,
                            min_value=min_value,
                            max_value=max_value,
                            min_step=min_step,
                            unit=unit,
                            valid_values=valid_values,
                            role=role,
                            integration_data=ZBParameterIntegrationData(
                                endpoint_id=endpoint.endpoint_id,
                                cluster_id=cluster.cluster_id,
                                attribute_id=attribute_id,
                                type=ZBParameterType.attribute,
                            ),
                            value=value,
                        )
                    )
                for command in [] if cluster.is_client else cluster.commands:
                    fields: list[Parameter] = []

                    # Command visibility: a system or manufacturer cluster's commands and those a
                    # control attribute sends (WRITE_COMMANDS) hidden; everyday one-tap
                    # actions -> user; every other command (schedule/credential/log
                    # management) -> setting.
                    if (
                        cluster.cluster_id in SYSTEM_CLUSTERS
                        or cluster.cluster_id in MANUFACTURER_CLUSTERS
                        or (cluster.cluster_id, command.id) in SYSTEM_COMMANDS
                    ):
                        visibility = ParameterVisibility.system
                    elif (cluster.cluster_id, command.id) in EVERYDAY_COMMANDS:
                        visibility = ParameterVisibility.user
                    else:
                        visibility = ParameterVisibility.setting

                    for i, field in enumerate(command.schema.fields):
                        min_value = None
                        max_value = None
                        valid_values: dict[int | float | str, str] | None = None

                        if hasattr(field.type, "min_value"):
                            min_value = field.type.min_value
                        if hasattr(field.type, "max_value"):
                            max_value = field.type.max_value
                        if isinstance(field.type, type) and issubclass(field.type, Enum):
                            valid_values = {member.value: member.name for member in field.type}

                        fields.append(
                            Parameter(
                                id=self._mapper.command_field_uuid(
                                    device.physical_id, endpoint.endpoint_id, cluster.cluster_id, command.id, i
                                ),
                                name=field.name,
                                data_type=self._mapper.parse_zigbee_data_type(field.type),
                                role=ParameterRole.control,
                                visibility=ParameterVisibility.setting,
                                min_value=min_value,
                                max_value=max_value,
                                valid_values=valid_values,
                                integration_data=None,
                            )
                        )
                    parameters.append(
                        ZBParameterState(
                            id=self._mapper.command_parameter_uuid(
                                device.physical_id, endpoint.endpoint_id, cluster.cluster_id, command.id
                            ),
                            name=command.name,
                            data_type=ParameterDataType.struct if fields else ParameterDataType.none,
                            role=ParameterRole.control,
                            fields=json.loads(json.dumps([f.model_dump(mode="json") for f in fields]))
                            if fields
                            else None,
                            visibility=visibility,
                            integration_data=ZBParameterIntegrationData(
                                endpoint_id=endpoint.endpoint_id,
                                cluster_id=cluster.cluster_id,
                                command_id=command.id,
                                type=ZBParameterType.command,
                            ),
                            value=None,
                        )
                    )
        device.parameters = parameters
        main = self._get_main_parameter(parameters)
        if device.main_parameter is None or not device.can_set_main_parameter(device.main_parameter):
            device.main_parameter = main.id if main else None  # else the user's pick stays
        log.debug(
            f"[FETCH] mapped schema {_zb_path(device, zbdevice)}\n\t"
            + "\n\t".join(
                f"  {p.role.value:8} {p.visibility.value:8} {p.data_type.value:10} {p.name}  id={p.id}"
                for p in parameters
            ),
        )
        return answered or not any(
            self._readable_attribute_ids(cluster)
            for endpoint in zbdevice.non_zdo_endpoints
            for cluster in _server_clusters(endpoint)
        )

    async def _replace_unusable_main_parameter(self, device: ZBDevice, state: ZBDeviceState):
        """The Hub keeps a paired device's main parameter as long as it exists, also once a newer mapping hides it
        (OnOff.toggle), and a tap then does nothing. One that still works stays: it may be the user's choice."""
        if None in (device.main_parameter, state.main_parameter) or state.can_set_main_parameter(device.main_parameter):
            return
        async with self.platform.device_repository(self) as device_repository:
            stored = await device_repository.get(physical_id=device.physical_id, as_=ZBDevice)
            if stored is not None:
                stored.main_parameter = state.main_parameter
                await device_repository.save(stored)

    async def _configure_reports(self, zbdevice: ZPDevice):
        """Has the device report its changes, at Home Assistant's intervals: a binding per cluster to the Hub, and
        when to report. Without them most devices never do. The device keeps both."""
        if zbdevice.skip_configuration or getattr(_quirk_definition(zbdevice), "skip_configuration", False):
            # its quirk knows that it reports by itself, or can't be asked
            return
        for endpoint in zbdevice.non_zdo_endpoints:
            for cluster in _server_clusters(endpoint):
                reporting = {
                    attribute: ReportingConfig(
                        min_interval=config[0],
                        max_interval=config[1],
                        reportable_change=config[2],  # ty: ignore[invalid-argument-type]  # a float for float attributes
                    )
                    for attribute_id, attribute in cluster.attributes.items()
                    if (config := ZHA_REPORTING.get((cluster.cluster_id, attribute_id)))
                    and not cluster.is_attribute_unsupported(attribute_id)
                }
                if not reporting and cluster.cluster_id != IasZone.cluster_id:
                    continue
                try:
                    await cluster.bind()
                    if reporting:
                        await cluster.configure_reporting_multiple(reporting)
                    if cluster.cluster_id == IasZone.cluster_id:
                        ieee = zbdevice.application.state.node_info.ieee
                        await cluster.write_attributes({IasZone.AttributeDefs.cie_addr.id: ieee})
                        await self.enroll(cluster)
                except (ZigbeeException, TimeoutError) as e:  # asleep or gone: the next fetch tries again
                    path = _zb_path(zbdevice=zbdevice, endpoint=endpoint, cluster=cluster, error=e)
                    log.warning(f"[REPORTS] {zbdevice.ieee}({zbdevice.model}) not set up: {path}")
                    return
        log.debug(f"[REPORTS] {zbdevice.ieee}({zbdevice.model}) set up")

    @staticmethod
    async def enroll(cluster: zigpy.zcl.Cluster):
        """Takes an IAS zone in: it tells its alarms to no one else."""
        await cluster.enroll_response(enroll_response_code=IasZone.EnrollResponse.Success, zone_id=0)

    async def send_command(self, command: DeviceCommand, device: ZBDevice, parameter: ZBParameter):
        if not self._application:
            raise self._not_started()

        ieee = self._mapper.convert_str_to_eui64(device.integration_data.ieee)

        if not (zbdevice := self._application.devices.get(ieee)):
            raise DeviceNotFoundError(f"Device {ieee} not found in ZigBee network")
        if not (endpoint := zbdevice.endpoints.get(parameter.integration_data.endpoint_id)):
            raise InvalidCommandError(f"Endpoint {parameter.integration_data.endpoint_id} not found")
        # endpoints[0] is the device's ZDO; a real parameter always lives on a numbered Endpoint.
        # Narrowing here fixes it for every downstream use (in_clusters, _zb_path, _check_zcl_failures).
        if not isinstance(endpoint, zigpy.endpoint.Endpoint):
            raise InvalidCommandError(
                f"Endpoint {parameter.integration_data.endpoint_id} is the ZDO, not a device endpoint"
            )
        if not (cluster := endpoint.in_clusters.get(parameter.integration_data.cluster_id)):
            raise InvalidCommandError(f"Cluster {parameter.integration_data.cluster_id} not found")

        attribute_id = parameter.integration_data.attribute_id
        write = None
        if attribute_id is not None:
            if parameter.role != ParameterRole.control:
                raise InvalidCommandError(f"Parameter '{parameter.name}' is not a control parameter")
            # The relay pre-derives a main-tap's value (bool / cycle / button) before dispatch, so
            # an attribute write just sends it — the cycle logic lives in the relay, not here.
            if command.value is None:
                raise InvalidCommandError(f"No value to send for '{parameter.name}'")
            write = WRITE_COMMANDS.get((cluster.cluster_id, attribute_id))

        if attribute_id is not None and write is None:
            value = self._mapper.attribute_wire_value(cluster.cluster_id, attribute_id, command.value)
            try:
                result = await cluster.write_attributes({attribute_id: value})
            except (DeliveryError, TimeoutError) as e:
                raise DeviceUnreachableError(f"Device {device.integration_data.ieee} didn't answer: {e}") from e
            except (ValueError, TypeError) as e:
                raise InvalidCommandError(f"Invalid value for '{parameter.name}': {e}") from e
            _check_zcl_failures(
                {r.attrid: r.status for r in result[0]},
                cluster,
                "[CMD]",
                device=device,
                zbdevice=zbdevice,
                endpoint=endpoint,
            )
            log.info(f"[CMD] write_attributes {_zb_path(device, zbdevice, endpoint, cluster, attribute_id)}")
        else:
            arguments: Any
            if write is not None:
                zbcommand, arguments = self._write_command(cluster, write, command.value)
            elif not (zbcommand := cluster.commands_by_name.get(parameter.name)):
                raise InvalidCommandError(f"Command {parameter.name} not found in cluster")
            else:
                # A value-less send (e.g. tapping the main parameter) falls back to the arguments this
                # command was set up with as a main parameter — see integration_data.default_arguments.
                arguments = command.value if command.value is not None else parameter.integration_data.default_arguments
            if isinstance(arguments, dict):
                # A struct value is keyed by sub-parameter id (SDK), zigpy takes field names. Name
                # keys (e.g. default_arguments) pass through as-is.
                names = self._command_field_names(
                    device.physical_id,
                    parameter.integration_data.endpoint_id,
                    parameter.integration_data.cluster_id,
                    zbcommand,
                )
                arguments = {names.get(str(key), str(key)): value for key, value in arguments.items()}
            try:
                if isinstance(arguments, dict):
                    result = await cluster.command(zbcommand.id, **arguments)
                elif arguments is not None:
                    result = await cluster.command(zbcommand.id, arguments)
                else:
                    result = await cluster.command(zbcommand.id)
            except (DeliveryError, TimeoutError) as e:
                raise DeviceUnreachableError(f"Device {device.integration_data.ieee} didn't answer: {e}") from e
            except (ValueError, TypeError) as e:
                raise InvalidCommandError(f"Invalid value for '{parameter.name}': {e}") from e
            # cluster.command returns the DefaultResponse or cluster-specific response;
            # check status field if present (DefaultResponse carries it)
            if hasattr(result, "status") and result.status != ZCLStatus.SUCCESS:
                raise CommandRejectedError(
                    f"[CMD] command failure {_zb_path(device, zbdevice, endpoint, cluster)}: "
                    f"status={result.status.name}"
                )

    # -------------------------------------------------------------------------
    # Device -> Hub: Zigbee network events (zigpy listener) & availability
    # -------------------------------------------------------------------------

    def connection_lost(self, exc: Exception | None):
        """zigpy lost the radio (the stick re-enumerated, or the service in front of it restarted) and doesn't
        reconnect by itself: reopen it in place. An unplugged stick stops Zigbee through its lost need instead."""
        log.warning(f"[RADIO] connection lost: {exc!r}")
        if self._reconnecting:
            self._reconnecting.cancel()  # lost again while it reopened: start over
        self._reconnecting = asyncio.create_task(self._reconnect())
        self._reconnecting.add_done_callback(_log_task_exception)

    async def _reconnect(self):
        async with self._radio_lock:
            if time.monotonic() - self._opened_at >= self.STABLE_RUN:
                self._reopens = 0
            for physical_id in list(self._connected_devices):  # unreachable until the radio is back
                await self._set_availability(physical_id, False)
            lost = list(self._majordom_discoveries)
            await self._close()
            for discovery_id in lost:
                await self.output.controller_did_lose_discovery(self, discovery_id)
            for delay in self.RECONNECT_DELAYS[self._reopens :]:
                self._reopens += 1
                await asyncio.sleep(delay)
                try:
                    await self._open()
                except Exception as e:
                    log.warning(f"[RADIO] reconnecting failed: {e!r}")
                    await self._close()
                else:
                    log.info("[RADIO] reconnected")
                    if self._reconnecting is asyncio.current_task():  # unless a loss meanwhile started another
                        self._reconnecting = None
                    return
        error = IntegrationError("radio-lost", "Lost the connection to the Zigbee radio.", is_still_running=False)
        await self.output.controller_did_encounter_error(self, error)

    def device_joined(self, device: ZPDevice):
        """A device joined the Zigbee network (only happens while the permit-join window is open)."""
        log.debug(f"[JOIN] ieee={device.ieee}  nwk=0x{device.nwk:04X}")
        physical_id = self._mapper.device_uuid_from_ieee(device.ieee)
        # Zigbee has no separate "discovery": a device is on the network as soon as it joins.
        # We hold it in the awaiting list and disconnect it if it isn't paired in majordom within
        # the window (see _disconnect_unpaired_discovery). An already-paired device that merely
        # rejoined is handled in device_initialized, not here.
        self._create_task(self._disconnect_unpaired_discovery(physical_id, device.ieee))

    def device_initialized(self, device: ZPDevice):
        """A device finished interviewing and is ready to talk. Fires both for a brand-new join
        and when an already-paired device rejoins the network after being offline."""
        log.debug(
            f"[INIT] ieee={device.ieee}  nwk=0x{device.nwk:04X}  "
            f"model={device.model!r}  manufacturer={device.manufacturer!r}"
        )
        physical_id = self._mapper.device_uuid_from_ieee(device.ieee)

        # Already paired in majordom -> a mid-session reconnect: re-subscribe and mark it back
        # online instead of surfacing it as a fresh discovery.
        if physical_id in self._connected_devices:
            self._connected_devices[physical_id] = device
            self._create_task(self._subscribe(physical_id, device))
            self._create_task(self._set_availability(physical_id, True))
            return

        # Awaiting pairing and re-initialized -> just (re)subscribe.
        if physical_id in self.discoveries:
            self._awaiting_zb_discoveries[physical_id] = device
            self._create_task(self._subscribe(physical_id, device))
            return

        # Otherwise it's a new, not-yet-paired device -> surface it as a discovery.
        discovery = Discovery(
            id=physical_id,
            integration=NonEmptyStr(self.key),
            expected_credentials_options=[CredentialsType.none],
            expiration=None,
            transport=NonEmptyStr("ZIGBEE"),
            device_manufacturer=device.manufacturer or None,
            device_name=NonEmptyStr(device.name),
            device_category=_category(device),
            device_icon=None,
            product=product_identity(device),
        )
        self._majordom_discoveries[physical_id] = discovery
        self._awaiting_zb_discoveries[physical_id] = device
        log.debug(f"[DISCOVERY] ieee={device.ieee}  discovery_id={physical_id}")
        self._create_task(self.output.controller_did_receive_discovery(self, discovery))

    def device_left(self, device: ZPDevice):
        """A device left the Zigbee network. If it's one of ours, mark it unavailable so the app
        reflects it; the pairing stays in the DB so it comes back online on rejoin."""
        log.debug(f"[LEFT] ieee={device.ieee}  nwk=0x{device.nwk:04X}")
        physical_id = self._mapper.device_uuid_from_ieee(device.ieee)
        if physical_id in self._connected_devices:
            self._create_task(self._set_availability(physical_id, False))

    def handle_message(self, device: ZPDevice, *_):
        """Any message from a device: one held unavailable is back."""
        physical_id = self._mapper.device_uuid_from_ieee(device.ieee)
        if self._availability.get(physical_id) is False and physical_id in self._connected_devices:
            self._create_task(self._set_availability(physical_id, True))

    async def _set_availability(self, physical_id: UUID, available: bool):
        """Single funnel for availability transitions — dedupes so the Hub is only told on an
        actual change, and translates it into the framework's connect / lose callbacks."""
        if self._availability.get(physical_id) == available:
            return
        self._availability[physical_id] = available
        if available:
            await self.output.controller_did_connect_device(self, physical_id=physical_id)
        else:
            await self.output.controller_did_lose_device(self, physical_id=physical_id)

    # -------------------------------------------------------------------------
    # Private helpers
    # -------------------------------------------------------------------------

    async def _read_cluster_attributes(
        self,
        device: ZBDevice,
        zbdevice: ZPDevice,
        endpoint: zigpy.endpoint.Endpoint,
        cluster: zigpy.zcl.Cluster,
        ids: list[int],
        *,
        only_cache: bool = False,
        log_prefix: str = "[READ]",
        timeout: float | None = None,
        deadline: float = math.inf,
    ) -> dict[int, object] | None:
        """The values read, each request cut at ``_READ_TIMEOUT`` or ``deadline`` (loop time); None when the device
        answered no request."""
        loop = asyncio.get_running_loop()
        attr_values: dict[int, object] = {}
        replied = False
        chunks = [ids[i : i + _MAX_ATTRS_PER_REQUEST] for i in range(0, len(ids), _MAX_ATTRS_PER_REQUEST)]
        for chunk in chunks:
            try:
                # read_attributes accepts attribute names/ids/defs; we only pass ids, and list
                # invariance is the only reason the plain list[int] doesn't fit the wider param type.
                async with asyncio.timeout_at(min(loop.time() + _READ_TIMEOUT, deadline)):
                    values, failures = await cluster.read_attributes(
                        cast("list[int | str | ZCLAttributeDef]", chunk), only_cache=only_cache, timeout=timeout
                    )
            except TimeoutError as e:
                log_level = log.error if cluster.cluster_id in MAIN_PARAMETER_BY_CLUSTER else log.warning
                # A listed but unanswered optional cluster (e.g. Metering on a Tuya relay): the
                # remaining chunks would time out too, so don't wait for each of them.
                log_level(
                    f"{log_prefix} read_attributes timeout "
                    f"{_zb_path(device, zbdevice, endpoint, cluster, attr_ids=chunk, error=e)}"
                )
                await asyncio.sleep(_INTER_CHUNK_DELAY)  # let bellows send pending ASH ACKs
                break
            except Exception as e:
                log.error(
                    f"{log_prefix} read_attributes error "
                    f"{_zb_path(device, zbdevice, endpoint, cluster, attr_ids=chunk, error=e)}"
                )
                await asyncio.sleep(_INTER_CHUNK_DELAY)  # let bellows send pending ASH ACKs
                continue
            await asyncio.sleep(_INTER_CHUNK_DELAY)  # pace chunks to prevent NCP ACK timeout
            replied = True
            attr_values.update(values)
            _check_zcl_failures(
                failures,
                cluster,
                log_prefix,
                device=device,
                zbdevice=zbdevice,
                endpoint=endpoint,
                raise_errors=False,
            )
        return attr_values if replied else None

    @staticmethod
    def _readable_attribute_ids(cluster: zigpy.zcl.Cluster) -> list[int]:
        return [
            attr_id
            for attr_id, attribute in cluster.attributes.items()
            if not _is_absent(cluster, attr_id) and not is_security_key(attribute)
        ]

    @classmethod
    def _is_unimplemented(cls, cluster: zigpy.zcl.Cluster) -> bool:
        """Listed in the simple descriptor, but the device reported every attribute unsupported."""
        return bool(cluster.attributes) and not cls._readable_attribute_ids(cluster)

    def _not_started(self) -> IntegrationUnavailableError:
        if self._reconnecting:
            return IntegrationUnavailableError("The Zigbee radio is reconnecting")
        return IntegrationUnavailableError("ZigBee application is not started")

    # -------------------------------------------------------------------------
    # Thread's channel
    # -------------------------------------------------------------------------

    THREAD_CHANNEL_ERROR: ClassVar[str] = "thread-channel"
    _thread_clash = False  # its error reported, not resolved yet

    def _thread_channel(self) -> int | None:
        """The channel Zigbee has to be on for Thread: a multi-PAN radio listens on one, and the Thread network the
        user imported stays on its own (the Hub's own follows Zigbee instead)."""
        if not self.peripherals.endpoint("zigbee").params.get("multipan") or self.platform.thread_origin != "imported":
            return None
        return self.platform.thread_channel

    async def _share_channel_with_thread(self):
        """Move onto Thread's channel a network with no devices yet; with devices, ask the user which network moves."""
        assert self._application is not None, "started"
        channel = self._thread_channel()
        if channel is None or channel == self._application.state.network_info.channel:
            await self._resolve_thread_clash()
        elif any(device.nwk != 0x0000 for device in self._application.devices.values()):
            message = (
                f"The imported Thread network is on channel {channel}, the Zigbee network on "
                f"{self._application.state.network_info.channel}: the radio serves both on one. Move Thread (every "
                "border router and Thread device follows) or move Zigbee (sleeping devices may need a wake or re-pair)."
            )
            actions = (ErrorAction("move-thread", "Move Thread"), ErrorAction("move-zigbee", "Move Zigbee"))
            self._thread_clash = True
            await self.output.controller_did_encounter_error(
                self, IntegrationError(self.THREAD_CHANNEL_ERROR, message, actions=actions)
            )
        else:
            await self._move_to(channel)

    async def _move_to(self, channel: int):
        assert self._application is not None, "started"
        log.info(f"[CHANNEL] moving the network to Thread's channel {channel}")
        await self._application.move_network_to_channel(channel)
        self.settings.channel = channel
        await self._resolve_thread_clash()

    async def _resolve_thread_clash(self):
        if self._thread_clash:
            self._thread_clash = False
            await self.output.controller_did_resolve_error(self, self.THREAD_CHANNEL_ERROR)

    @override
    async def perform_error_action(self, error_id: str, action_id: str):
        if error_id == self.THREAD_CHANNEL_ERROR and (channel := self._thread_channel()) is not None:
            if action_id == "move-zigbee":
                return await self._move_to(channel)
            if action_id == "move-thread":
                await self.platform.adopt_thread_network()  # the Hub's border routers move it onto Zigbee's
                return await self._resolve_thread_clash()
        await super().perform_error_action(error_id, action_id)

    @override
    async def platform_facts_did_change(self, before: Platform) -> bool:
        if self._application is not None and (self.platform.thread_dataset, self.platform.thread_origin) != (
            before.thread_dataset,
            before.thread_origin,
        ):
            await self._share_channel_with_thread()
        return True

    def _create_task[T](self, coro: Coroutine[Any, Any, T]) -> asyncio.Task[T]:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(_log_task_exception)
        return task

    def _is_subscribed(self, physical_id: UUID, device: ZPDevice) -> bool:
        subscribed = {id(cluster) for cluster, _ in self._subscriptions.get(physical_id, [])}
        return subscribed == {
            id(cluster) for endpoint in device.non_zdo_endpoints for cluster in _state_clusters(endpoint)
        }

    async def _subscribe(self, physical_id: UUID, device: ZPDevice):
        """Listens to the device's attribute reports, once: a rejoin keeps a plain device's clusters."""
        for _, listener in self._subscriptions.pop(physical_id, []):
            listener.remove()
        subscriptions = self._subscriptions[physical_id] = []
        for endpoint in device.non_zdo_endpoints:
            for cluster in _state_clusters(endpoint):
                subscriptions.append((cluster, ZBAttributeUpdatedListener(self, physical_id, cluster)))

    async def _disconnect_unpaired_discovery(self, discovery_id: UUID, ieee: EUI64):
        await asyncio.sleep(300)  # 5 minutes
        if discovery_id not in self._majordom_discoveries and discovery_id in self._connected_devices:
            # if the device was connected
            return
        log.info(f"[REMOVE] {ieee} wasn't paired within 5 minutes: removing it from the network")
        assert self._application  # _close() cancels this task in the same step it lets go of the application
        await self._application.remove(ieee)
        self._awaiting_zb_discoveries.pop(discovery_id, None)
        if self._majordom_discoveries.pop(discovery_id, None) is not None:
            await self.output.controller_did_lose_discovery(self, discovery_id)

    def _command_field_names(
        self, physical_id: UUID, endpoint_id: int, cluster_id: int, zbcommand: ZCLCommandDef
    ) -> dict[str, str]:
        """Sub-parameter id (as str) -> zigpy field name, for a command parameter's fields."""
        fields = enumerate(zbcommand.schema.fields)
        return {
            str(self._mapper.command_field_uuid(physical_id, endpoint_id, cluster_id, zbcommand.id, i)): field.name
            for i, field in fields
        }

    @staticmethod
    def _attribute_name(
        cluster: zigpy.zcl.Cluster, attribute: ZCLAttributeDef, attr_values: Mapping[int, object]
    ) -> str:
        """ZCL's, or what the sensor senses where ZCL's says only that it's a sensor."""
        if (cluster.cluster_id, attribute.id) == ZONE_STATUS:
            zone_type = attr_values.get(ZONE_TYPE, cluster.get(ZONE_TYPE))
            return ZONE_NAMES.get(cast(int, zone_type), attribute.name)
        endpoint = cluster.endpoint
        if cluster.is_client and endpoint.profile_id == zha.PROFILE_ID:  # on: open (Home Assistant's Opening)
            return attribute.name if endpoint.device_type == zha.DeviceType.OCCUPANCY_SENSOR else "door_open"
        return attribute.name

    @staticmethod
    def _write_command(
        cluster: zigpy.zcl.Cluster, write: WriteCommand, value: Any
    ) -> tuple[ZCLCommandDef, dict[str, Any] | None]:
        """The command, with its arguments, that sets a read-only state attribute to ``value``."""
        if (command_id := write.by_value.get(value)) is not None:
            return cluster.server_commands[command_id], None
        if write.command_id is None:
            raise InvalidCommandError(f"{cluster.name} state {value!r} cannot be set from MajorDom")
        return cluster.server_commands[write.command_id], {**write.arguments, write.field: value}

    @staticmethod
    def _get_main_parameter(parameters: list[ParameterState[ZBParameterIntegrationData]]) -> ParameterState | None:
        """The parameter for the device's one-tap action on the room view, in cluster priority order (see
        MAIN_PARAMETER_BY_CLUSTER), its tap cycle set; None without a sensible one."""
        for spec_cluster_id, spec in MAIN_PARAMETER_BY_CLUSTER.items():
            candidate: MainParameterSpec | None = spec
            while candidate is not None:
                for parameter in parameters:
                    data = parameter.integration_data
                    target_id = data.command_id if candidate.is_command else data.attribute_id
                    if (data.cluster_id, target_id) != (spec_cluster_id, candidate.target_id):
                        continue
                    if parameter.role is not ParameterRole.control:
                        continue
                    if candidate.cycle:
                        parameter.default_value = set(candidate.cycle)
                    return parameter
                candidate = candidate.fallback
        return None
