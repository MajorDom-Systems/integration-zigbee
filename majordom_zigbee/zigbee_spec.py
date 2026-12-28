from typing import Any, NamedTuple

from majordom_integration_sdk.schemas.device import DeviceCategory
from majordom_integration_sdk.schemas.parameter import ParameterRole, ParameterUnit, ParameterVisibility
from zigpy.profiles import zha, zll
from zigpy.zcl.clusters.security import IasZone
from zigpy.zcl.foundation import DataTypeId, ZCLAttributeDef

from .zigbee_spec_zha import ZHA_ATTRIBUTE_UX

# A device type's category, by its profile. Not here: IAS_ZONE, which its zone type tells; outputs, outlets and plugs,
# since what they drive may be a garage door: with no category the app tells it by the name
CATEGORIES: dict[int, dict[int, DeviceCategory]] = {
    zha.PROFILE_ID: {
        zha.DeviceType.ON_OFF_LIGHT: DeviceCategory.light,
        zha.DeviceType.DIMMABLE_LIGHT: DeviceCategory.light,
        zha.DeviceType.COLOR_DIMMABLE_LIGHT: DeviceCategory.light,
        zha.DeviceType.ON_OFF_LIGHT_SWITCH: DeviceCategory.light,
        zha.DeviceType.DIMMER_SWITCH: DeviceCategory.light,
        zha.DeviceType.COLOR_DIMMER_SWITCH: DeviceCategory.light,
        zha.DeviceType.ON_OFF_BALLAST: DeviceCategory.light,
        zha.DeviceType.DIMMABLE_BALLAST: DeviceCategory.light,
        zha.DeviceType.COLOR_TEMPERATURE_LIGHT: DeviceCategory.light,
        zha.DeviceType.EXTENDED_COLOR_LIGHT: DeviceCategory.light,
        zha.DeviceType.HEATING_COOLING_UNIT: DeviceCategory.climate,
        zha.DeviceType.THERMOSTAT: DeviceCategory.climate,
        zha.DeviceType.TEMPERATURE_SENSOR: DeviceCategory.climate,
        zha.DeviceType.MINI_SPLIT_AC: DeviceCategory.climate,
        zha.DeviceType.DOOR_LOCK: DeviceCategory.security,
        zha.DeviceType.DOOR_LOCK_CONTROLLER: DeviceCategory.security,
        zha.DeviceType.SHADE: DeviceCategory.security,
        zha.DeviceType.SHADE_CONTROLLER: DeviceCategory.security,
        zha.DeviceType.WINDOW_COVERING_DEVICE: DeviceCategory.security,
        zha.DeviceType.WINDOW_COVERING_CONTROLLER: DeviceCategory.security,
        zha.DeviceType.IAS_CONTROL: DeviceCategory.security,
        zha.DeviceType.IAS_ANCILLARY_CONTROL: DeviceCategory.security,
        zha.DeviceType.IAS_WARNING_DEVICE: DeviceCategory.security,
        zha.DeviceType.SIMPLE_SENSOR: DeviceCategory.sensors,
        zha.DeviceType.LIGHT_SENSOR: DeviceCategory.sensors,
        zha.DeviceType.OCCUPANCY_SENSOR: DeviceCategory.sensors,
        zha.DeviceType.LIGHT_LEVEL_SENSOR: DeviceCategory.sensors,
        zha.DeviceType.PRESSURE_SENSOR: DeviceCategory.sensors,
        zha.DeviceType.FLOW_SENSOR: DeviceCategory.sensors,
        zha.DeviceType.ON_OFF_SENSOR: DeviceCategory.sensors,
        zha.DeviceType.ON_OFF_SWITCH: DeviceCategory.other,
        zha.DeviceType.LEVEL_CONTROL_SWITCH: DeviceCategory.other,
        zha.DeviceType.SCENE_SELECTOR: DeviceCategory.other,
        zha.DeviceType.CONFIGURATION_TOOL: DeviceCategory.other,
        zha.DeviceType.REMOTE_CONTROL: DeviceCategory.other,
        zha.DeviceType.COMBINED_INTERFACE: DeviceCategory.other,
        zha.DeviceType.RANGE_EXTENDER: DeviceCategory.other,
        zha.DeviceType.CONSUMPTION_AWARENESS_DEVICE: DeviceCategory.other,
        zha.DeviceType.HOME_GATEWAY: DeviceCategory.other,
        zha.DeviceType.WHITE_GOODS: DeviceCategory.other,
        zha.DeviceType.METER_INTERFACE: DeviceCategory.other,
        zha.DeviceType.PUMP: DeviceCategory.other,
        zha.DeviceType.PUMP_CONTROLLER: DeviceCategory.other,
        zha.DeviceType.COLOR_CONTROLLER: DeviceCategory.other,
        zha.DeviceType.COLOR_SCENE_CONTROLLER: DeviceCategory.other,
        zha.DeviceType.NON_COLOR_CONTROLLER: DeviceCategory.other,
        zha.DeviceType.NON_COLOR_SCENE_CONTROLLER: DeviceCategory.other,
        zha.DeviceType.CONTROL_BRIDGE: DeviceCategory.other,
    },
    zll.PROFILE_ID: {
        zll.DeviceType.ON_OFF_LIGHT: DeviceCategory.light,
        zll.DeviceType.DIMMABLE_LIGHT: DeviceCategory.light,
        zll.DeviceType.COLOR_LIGHT: DeviceCategory.light,
        zll.DeviceType.EXTENDED_COLOR_LIGHT: DeviceCategory.light,
        zll.DeviceType.COLOR_TEMPERATURE_LIGHT: DeviceCategory.light,
        zll.DeviceType.ON_OFF_SENSOR: DeviceCategory.sensors,
        zll.DeviceType.COLOR_CONTROLLER: DeviceCategory.other,
        zll.DeviceType.COLOR_SCENE_CONTROLLER: DeviceCategory.other,
        zll.DeviceType.CONTROLLER: DeviceCategory.other,
        zll.DeviceType.SCENE_CONTROLLER: DeviceCategory.other,
        zll.DeviceType.CONTROL_BRIDGE: DeviceCategory.other,
    },
}

# What an IAS zone detects; the types missing say nothing of it
CATEGORIES_BY_ZONE_TYPE: dict[int, DeviceCategory] = {
    IasZone.ZoneType.Standard_CIE: DeviceCategory.security,
    IasZone.ZoneType.Motion_Sensor: DeviceCategory.sensors,
    IasZone.ZoneType.Contact_Switch: DeviceCategory.security,
    IasZone.ZoneType.Fire_Sensor: DeviceCategory.fire_protection,
    IasZone.ZoneType.Water_Sensor: DeviceCategory.leak_protection,
    IasZone.ZoneType.Carbon_Monoxide_Sensor: DeviceCategory.fire_protection,
    IasZone.ZoneType.Personal_Emergency_Device: DeviceCategory.security,
    IasZone.ZoneType.Vibration_Movement_Sensor: DeviceCategory.sensors,
    IasZone.ZoneType.Remote_Control: DeviceCategory.security,
    IasZone.ZoneType.Key_Fob: DeviceCategory.security,
    IasZone.ZoneType.Key_Pad: DeviceCategory.security,
    IasZone.ZoneType.Standard_Warning_Device: DeviceCategory.security,
    IasZone.ZoneType.Glass_Break_Sensor: DeviceCategory.security,
    IasZone.ZoneType.Security_Repeater: DeviceCategory.security,
}

# What a server cluster adds to the device type, the main function first. Not here: IasWd, many smoke alarms' siren
CATEGORIES_BY_CLUSTER: dict[int, DeviceCategory] = {
    0x0101: DeviceCategory.security,  # DoorLock
    0x0102: DeviceCategory.security,  # WindowCovering
    0x0300: DeviceCategory.light,  # Color
    0x0201: DeviceCategory.climate,  # Thermostat
    0x0202: DeviceCategory.climate,  # Fan
    0x0406: DeviceCategory.sensors,  # OccupancySensing
    0x0402: DeviceCategory.climate,  # TemperatureMeasurement
    0x0405: DeviceCategory.climate,  # RelativeHumidity
    0x0400: DeviceCategory.sensors,  # IlluminanceMeasurement
}

# Tuya's own cluster: a device talking over it often calls itself a smart plug, whatever it is
TUYA_CLUSTER = 0xEF00


class MainParameterSpec(NamedTuple):
    """Value of MAIN_PARAMETER_BY_CLUSTER, keyed by cluster_id: what makes a sensible one-tap
    main_parameter for a device exposing that cluster. Iteration order is priority order — the
    first cluster below that a device exposes wins.

    - attribute main (default): ``target_id`` is an attribute id; a tap sets its next value. A bool flips; of
      anything else ``cycle`` is the value subset the tap rotates through (e.g. off/on for a toggle). It's stored
      on the parameter's ``default_value`` at pairing so the relay derives the next value.
    - command main (``is_command=True``): ``target_id`` is the id of a command that takes no arguments.
    ``fallback`` is tried when the device lacks this one (an optional attribute).
    """

    target_id: int
    cycle: list[int] | None = None
    is_command: bool = False
    fallback: "MainParameterSpec | None" = None


MAIN_PARAMETER_BY_CLUSTER: dict[int, MainParameterSpec] = {
    0x0006: MainParameterSpec(0x0000),  # OnOff.on_off
    # WindowCovering.current_position_lift_percentage open <-> closed; without a position, up_open
    0x0102: MainParameterSpec(0x0008, cycle=[0, 100], fallback=MainParameterSpec(0x00, is_command=True)),
    0x0101: MainParameterSpec(0x0000, cycle=[1, 2]),  # DoorLock.lock_state locked <-> unlocked
    0x0202: MainParameterSpec(0x0000, cycle=[0x00, 0x04]),  # FanControl.fan_mode off <-> on
}


class WriteCommand(NamedTuple):
    """How a value set on a read-only state attribute reaches the device: a value in ``by_value`` sends that
    argument-less command; any other value sends ``command_id`` with the value as its ``field``, plus ``arguments``."""

    by_value: dict[Any, int] = {}
    command_id: int | None = None
    field: str = ""
    arguments: dict[str, Any] = {}


# Read-only state attributes set through their cluster's commands, so that one `control` parameter both shows the
# state and changes it. The mirror of Matter's WRITE_COMMANDS.
WRITE_COMMANDS: dict[tuple[int, int], WriteCommand] = {
    (0x0006, 0x0000): WriteCommand({False: 0x00, True: 0x01}),  # OnOff.on_off: off / on
    # LevelControl.current_level: with_on_off, as a brightness set on a lamp that is off turns it on
    (0x0008, 0x0000): WriteCommand(command_id=0x04, field="level", arguments={"transition_time": 0}),
    (0x0300, 0x0000): WriteCommand(  # Color.current_hue: move_to_hue the shortest way
        command_id=0x00, field="hue", arguments={"direction": 0, "transition_time": 0}
    ),
    (0x0300, 0x0001): WriteCommand(command_id=0x03, field="saturation", arguments={"transition_time": 0}),
    (0x0300, 0x0007): WriteCommand(  # Color.color_temperature: move_to_color_temp
        command_id=0x0A, field="color_temp_mireds", arguments={"transition_time": 0}
    ),
    # DoorLock.lock_state: lock_door / unlock_door (a PIN goes with the commands themselves)
    (0x0101, 0x0000): WriteCommand({1: 0x00, 2: 0x01}),
    (0x0102, 0x0008): WriteCommand(  # WindowCovering lift: 0 up_open, 100 down_close, else go_to_lift_percentage
        {0: 0x00, 100: 0x01}, command_id=0x05, field="percentage_lift_value"
    ),
    (0x0102, 0x0009): WriteCommand(command_id=0x08, field="percentage_tilt_value"),
}

# Sent through their cluster's control attribute (see WRITE_COMMANDS), so not offered beside it
SYSTEM_COMMANDS: set[tuple[int, int]] = {
    (0x0006, 0x00),
    (0x0006, 0x01),
    (0x0006, 0x02),  # OnOff off / on / toggle
    (0x0008, 0x00),
    (0x0008, 0x04),  # LevelControl move_to_level / _with_on_off
    (0x0300, 0x00),
    (0x0300, 0x03),
    (0x0300, 0x06),
    (0x0300, 0x07),
    (0x0300, 0x0A),  # Color move_to_hue / _saturation / _hue_and_saturation / _color / _color_temp
    (0x0102, 0x05),
    (0x0102, 0x08),  # WindowCovering go_to_lift_percentage / go_to_tilt_percentage
}


SYSTEM_CLUSTERS: set[int] = {
    0x0000,  # Basic
    0x0003,  # Identify
    0x0004,  # Groups
    0x0005,  # Scenes
    0x000A,  # Time
    0x000B,  # RSSI
    0x0019,  # OTA
    0x1000,  # Touchlink
}

# Green Power's proxy serves the network, not the user: never read (an unanswered read costs a fetch seconds) nor
# exposed. Routers list it on its own endpoint.
GREEN_POWER_ENDPOINT = 242
GREEN_POWER_CLUSTER = 0x0021
MANUFACTURER_CLUSTERS = range(0xFC00, 0x10000)


def is_security_key(attribute: ZCLAttributeDef) -> bool:
    """A network, link or master key (Commissioning's, Green Power's): never read, reported nor exposed. A quirk may
    type one as plain octets, so its name counts too."""
    return attribute.zcl_type == DataTypeId.key128 or attribute.name.endswith("_key")


# --- Visibility curation (see docs/device-integration/parameter-ux recipe) ------------
# Zigbee attributes carry a Report flag, which is a decent "this is a live reading" signal, so the
# controller keeps `reportable -> setting` as a fallback. Curation refines it:
#   - EVERYDAY_CONTROL_ATTRIBUTES: writable everyday controls -> user (+ forced control role, since
#     zigpy sometimes under-declares access, e.g. FanControl.fan_mode has no flags at all)
#   - USER_READINGS: readings that must show even if a device doesn't mark them reportable -> user
#   - metadata (divisors/multipliers/bounds/tolerances, see is_metadata_attribute) -> system, even
#     if reportable, and reused as metadata sources (min/max/step) for the real parameters

EVERYDAY_CONTROL_ATTRIBUTES: set[tuple[int, int]] = {
    (0x0202, 0x0000),  # FanControl.fan_mode (zigpy declares no access flags — force it)
    (0x0201, 0x0011),  # Thermostat.occupied_cooling_setpoint (the everyday "set the temp")
    (0x0201, 0x0012),  # Thermostat.occupied_heating_setpoint
    (0x0201, 0x001C),  # Thermostat.system_mode (off/heat/cool/auto)
}

USER_READINGS: set[tuple[int, int]] = {
    (0x0201, 0x0000),  # Thermostat.local_temperature
    (0x0402, 0x0000),  # TemperatureMeasurement.measured_value
    (0x0405, 0x0000),  # RelativeHumidity.measured_value
    (0x0400, 0x0000),  # IlluminanceMeasurement.measured_value
    (0x0406, 0x0000),  # OccupancySensing.occupancy
    (0x0001, 0x0021),  # PowerConfiguration.battery_percentage_remaining
    (0x0500, 0x0002),  # IasZone.zone_status
    (0x0101, 0x0003),  # DoorLock.door_state
    # Energy: the primary readings only (see CONFIG_HEAVY_CLUSTERS); the min/max/overload/phase-B/C
    # variants stay hidden.
    (0x0B04, 0x0304),  # ElectricalMeasurement.ac_frequency
    (0x0B04, 0x0505),  # ElectricalMeasurement.rms_voltage
    (0x0B04, 0x0508),  # ElectricalMeasurement.rms_current
    (0x0B04, 0x050B),  # ElectricalMeasurement.active_power
    (0x0B04, 0x0510),  # ElectricalMeasurement.power_factor
    (0x0702, 0x0000),  # Metering.current_summation_delivered
    (0x0702, 0x0400),  # Metering.instantaneous_demand
}

# Per-attribute visibility overrides (win over everything). For the handful of readings that would
# otherwise land in the wrong bucket via the fallback.
VISIBILITY_OVERRIDES: dict[tuple[int, int], ParameterVisibility] = {
    (0x0300, 0x0003): ParameterVisibility.system,  # Color.current_x (CIE machine encoding — redundant with hue/sat)
    (0x0300, 0x0004): ParameterVisibility.system,  # Color.current_y
    (0x0201, 0x0007): ParameterVisibility.setting,  # Thermostat.pi_cooling_demand (diagnostic, not everyday)
    (0x0201, 0x0008): ParameterVisibility.setting,  # Thermostat.pi_heating_demand
    (0x0001, 0x0020): ParameterVisibility.setting,  # PowerConfiguration.battery_voltage
    (0x0006, 0x4000): ParameterVisibility.system,  # OnOff.global_scene_control
    (0x0006, 0x4001): ParameterVisibility.setting,  # OnOff.on_time
    (0x0006, 0x4002): ParameterVisibility.setting,  # OnOff.off_wait_time
    (0x0008, 0x0001): ParameterVisibility.system,  # LevelControl.remaining_time
    **{(0x0008, i): ParameterVisibility.system for i in (0x04, 0x05, 0x06)},  # LevelControl.*_frequency
    (0x0008, 0x000F): ParameterVisibility.setting,  # LevelControl.options
}

# Clusters where `reportable` is a poor "user reading" signal because most reportable attributes
# are config/security/metadata: DoorLock (enable_* flags, event masks, credential counts) and the
# electrical clusters (dozens of min/max/overload/phase-B/C variants). Only curated USER_READINGS/
# EVERYDAY reach `user`; the rest fall to setting/system.
CONFIG_HEAVY_CLUSTERS: set[int] = {0x0101, 0x0B04, 0x0702}  # DoorLock, ElectricalMeasurement, Metering

# Commands that are everyday one-tap actions (-> user). Every other command on a non-system cluster
# defaults to `setting` (advanced: schedule/credential/log management). ids from zigpy definitions.
EVERYDAY_COMMANDS: set[tuple[int, int]] = {
    (0x0102, 0x00),
    (0x0102, 0x01),
    (0x0102, 0x02),  # WindowCovering up/down/stop
    (0x0101, 0x00),
    (0x0101, 0x01),  # DoorLock lock_door / unlock_door (credential/schedule cmds stay setting)
}

# Attributes that are scaling constants / bounds / counts rather than user-facing readings. They
# go to `system` and feed the metadata resolver. Curated set first; a conservative name heuristic
# (below) catches the long tail (e.g. ElectricalMeasurement's ~18 *_divisor/*_multiplier attrs).
METADATA_ATTRIBUTES: set[tuple[int, int]] = {
    (0x0400, 0x0001),  # Illuminance.min_measured_value
    (0x0400, 0x0002),  # Illuminance.max_measured_value
    (0x0402, 0x0001),  # Temperature.min_measured_value
    (0x0402, 0x0002),  # Temperature.max_measured_value
    (0x0405, 0x0001),  # Humidity.min_measured_value
    (0x0405, 0x0002),  # Humidity.max_measured_value
}

_METADATA_NAME_SUFFIXES: tuple[str, ...] = ("_divisor", "_multiplier")
_METADATA_NAME_EXACT: frozenset[str] = frozenset(
    {"min_measured_value", "max_measured_value", "tolerance", "min_level", "max_level"}
)


def is_metadata_attribute(cluster_id: int, attribute_id: int, name: str) -> bool:
    """Whether an attribute is a scaling constant / bound / count (metadata) rather than a
    user-facing reading — curated set first, conservative name heuristic as fallback."""
    if (cluster_id, attribute_id) in METADATA_ATTRIBUTES:
        return True
    return name.endswith(_METADATA_NAME_SUFFIXES) or name in _METADATA_NAME_EXACT


# --- The merged UX classification (priority ladder; see the zigbee README) --------------------
# Every source of a parameter's (visibility, role, unit) judgment funnels through classify_attribute.
# role/unit of None mean "keep what the caller derived from zigpy" (access flags / get_unit()).


class UxSpec(NamedTuple):
    visibility: ParameterVisibility
    role: ParameterRole | None = None
    unit: ParameterUnit | None = None


# zha unit strings / device_classes -> our ParameterUnit. Shared by the runtime quirk-v2 reader
# and mirrored (standalone) in scripts/harvest_zha.py. Unmapped -> None (keep get_unit()).
_ZHA_UNIT_BY_STRING: dict[str, ParameterUnit] = {
    "°C": ParameterUnit.celsius,
    "%": ParameterUnit.percentage,
    "V": ParameterUnit.volt,
    "A": ParameterUnit.ampere,
    "W": ParameterUnit.watt,
    "Hz": ParameterUnit.hertz,
    "lx": ParameterUnit.lux,
    "kWh": ParameterUnit.kwh,
    "ppm": ParameterUnit.ppm,
    "µg/m³": ParameterUnit.ugm3,
    "Pa": ParameterUnit.pascal,
    "hPa": ParameterUnit.pascal,
    "kPa": ParameterUnit.pascal,
    "K": ParameterUnit.kelvin,
    "mired": ParameterUnit.mired,
    "m³/h": ParameterUnit.m3h,
    "s": ParameterUnit.second,
}
_ZHA_UNIT_BY_DEVICE_CLASS: dict[str, ParameterUnit] = {
    "temperature": ParameterUnit.celsius,
    "humidity": ParameterUnit.percentage,
    "battery": ParameterUnit.percentage,
    "illuminance": ParameterUnit.lux,
    "power": ParameterUnit.watt,
    "voltage": ParameterUnit.volt,
    "current": ParameterUnit.ampere,
    "energy": ParameterUnit.kwh,
    "pressure": ParameterUnit.pascal,
    "frequency": ParameterUnit.hertz,
}


def unit_from_zha(device_class: str | None, unit: str | None) -> ParameterUnit | None:
    """Translate a zha/HA unit string or device_class to our ParameterUnit, or None if unknown."""
    if unit and unit in _ZHA_UNIT_BY_STRING:
        return _ZHA_UNIT_BY_STRING[unit]
    if device_class and device_class in _ZHA_UNIT_BY_DEVICE_CLASS:
        return _ZHA_UNIT_BY_DEVICE_CLASS[device_class]
    return None


def _our_attribute_ux() -> dict[tuple[int, int], UxSpec]:
    """Our hand curation as UX overrides — the single highest static-priority source (a human's
    call wins over harvested/quirk judgment). Built from the curated sets so there's one source
    of truth per attribute."""
    out: dict[tuple[int, int], UxSpec] = {}
    for key in USER_READINGS:
        out[key] = UxSpec(ParameterVisibility.user, ParameterRole.sensor)
    for key in EVERYDAY_CONTROL_ATTRIBUTES | WRITE_COMMANDS.keys():
        out[key] = UxSpec(ParameterVisibility.user, ParameterRole.control)
    for key, vis in VISIBILITY_OVERRIDES.items():
        out[key] = UxSpec(vis)
    return out


OUR_ATTRIBUTE_UX: dict[tuple[int, int], UxSpec] = _our_attribute_ux()


def _zha_uxspec(key: tuple[int, int]) -> UxSpec | None:
    t = ZHA_ATTRIBUTE_UX.get(key)
    if t is None:
        return None
    return UxSpec(ParameterVisibility(t[0]), ParameterRole(t[1]), ParameterUnit(t[2]))


# Flip to True once harvested + quirk coverage is validated on real devices: unmatched attributes
# then hide (system) instead of the reportable->setting heuristic. See the zigbee README (fallback).
_FALLBACK_HIDE_UNCURATED = False


def classify_attribute(
    cluster_id: int,
    attribute_id: int,
    name: str,
    *,
    writable: bool,
    reportable: bool,
    quirk_ux: UxSpec | None = None,
) -> tuple[UxSpec, str]:
    """Resolve an attribute's (visibility, role, unit) by the priority ladder, returning the spec
    and a source tag (for logging / drift). Ladder, first match wins:

      1. OUR_ATTRIBUTE_UX          — hand curation, a human's call wins over everything
      2. metadata / global attributes / manufacturer-on-system-cluster — forced system (safety)
      3. quirk_ux                  — v2 QuirkBuilder entity metadata (runtime, device-specific)
      4. ZHA_ATTRIBUTE_UX          — harvested standard-spec judgment
      5. system clusters, a manufacturer cluster's readings — hidden
      6. fallback policy           — heuristic; WARNS (uncurated attribute)
    """
    key = (cluster_id, attribute_id)

    if (spec := OUR_ATTRIBUTE_UX.get(key)) is not None:
        return spec, "ours"

    if is_metadata_attribute(cluster_id, attribute_id, name):
        return UxSpec(ParameterVisibility.system), "metadata"
    # Global attributes (cluster_revision, reporting_status) and manufacturer-specific ones on infrastructure
    # clusters stay hidden.
    if attribute_id in (0xFFFD, 0xFFFE) or (attribute_id >= 0xF000 and cluster_id in SYSTEM_CLUSTERS):
        return UxSpec(ParameterVisibility.system), "system"

    if quirk_ux is not None:
        return quirk_ux, "quirk-v2"

    if (spec := _zha_uxspec(key)) is not None:
        return spec, "zha"

    if cluster_id in SYSTEM_CLUSTERS or (cluster_id in MANUFACTURER_CLUSTERS and not writable):
        return UxSpec(ParameterVisibility.system), "system-cluster"

    # 6. Fallback policy (uncurated) — WARNS. Kept as a heuristic until coverage is validated.
    if _FALLBACK_HIDE_UNCURATED:
        return UxSpec(ParameterVisibility.system), "fallback-system"
    if writable:
        return UxSpec(ParameterVisibility.setting), "fallback-writable"
    if reportable and cluster_id not in CONFIG_HEAVY_CLUSTERS:
        return UxSpec(ParameterVisibility.setting), "fallback-reportable"
    return UxSpec(ParameterVisibility.system), "fallback-system"


class MetadataSource(NamedTuple):
    """Sibling attributes whose runtime VALUES provide a parameter's min/max — the device's own
    limit attributes (the ones we hide as metadata via ``is_metadata_attribute``). Priority 1 in the
    resolver: runtime sibling value > wire-type default. Mirrors Matter's ``MetadataSource``."""

    min_attr: int | None = None
    max_attr: int | None = None


# (cluster_id, attribute_id) of a shown parameter -> the sibling min/max limit attributes on the
# same cluster whose runtime values bound it. The mirror of Matter's METADATA_SOURCES.
METADATA_SOURCES: dict[tuple[int, int], MetadataSource] = {
    (0x0008, 0x0000): MetadataSource(0x0002, 0x0003),  # LevelControl.current_level <- min/max_level
    (0x0400, 0x0000): MetadataSource(0x0001, 0x0002),  # Illuminance.measured_value <- min/max_measured_value
    (0x0402, 0x0000): MetadataSource(0x0001, 0x0002),  # Temperature.measured_value <- min/max_measured_value
    (0x0403, 0x0000): MetadataSource(0x0001, 0x0002),  # Pressure.measured_value <- min/max_measured_value
    (0x0404, 0x0000): MetadataSource(0x0001, 0x0002),  # Flow.measured_value <- min/max_measured_value
    (0x0405, 0x0000): MetadataSource(0x0001, 0x0002),  # Humidity.measured_value <- min/max_measured_value
    # Thermostat setpoints bounded by the device's absolute-limit attributes.
    (0x0201, 0x0011): MetadataSource(0x0005, 0x0006),  # occupied_cooling_setpoint <- abs_min/max_cool_setpoint_limit
    (0x0201, 0x0012): MetadataSource(0x0003, 0x0004),  # occupied_heating_setpoint <- abs_min/max_heat_setpoint_limit
    (0x0300, 0x0007): MetadataSource(0x400B, 0x400C),  # Color.color_temperature <- color_temp_physical_min/max
}

# (cluster_id, attribute_id) -> its real bounds where the wire type's are wider; the device's own limits win.
ATTRIBUTE_RANGES: dict[tuple[int, int], tuple[int, int]] = {
    (0x0008, 0x0000): (1, 254),  # LevelControl.current_level
    (0x0300, 0x0000): (0, 254),  # Color.current_hue
    (0x0300, 0x0001): (0, 254),  # Color.current_saturation
    (0x0102, 0x0008): (0, 100),  # WindowCovering.current_position_lift_percentage
    (0x0102, 0x0009): (0, 100),  # WindowCovering.current_position_tilt_percentage
    (0x0001, 0x0021): (0, 200),  # PowerConfiguration.battery_percentage_remaining (see ATTRIBUTE_SCALE)
    (0x0405, 0x0000): (0, 10000),  # RelativeHumidity.measured_value (see ATTRIBUTE_SCALE)
}

# Multiplier of a raw attribute value to its ATTRIBUTE_UNITS unit.
ATTRIBUTE_SCALE: dict[tuple[int, int], float] = {
    (0x0001, 0x0020): 0.1,  # PowerConfiguration.battery_voltage
    (0x0001, 0x0021): 0.5,  # PowerConfiguration.battery_percentage_remaining
    (0x0002, 0x0000): 0.01,  # DeviceTemperature.current_temperature
    **{(0x0201, attribute_id): 0.01 for attribute_id in (0x00, 0x01, *range(0x03, 0x07), *range(0x11, 0x19))},
    (0x0201, 0x0010): 0.1,  # Thermostat.local_temperature_calibration
    (0x0201, 0x0019): 0.1,  # Thermostat.min_setpoint_dead_band
    # Temperature, humidity, leaf wetness, soil moisture: measured_value and its bounds
    **{(cluster_id, i): 0.01 for cluster_id in (0x0402, 0x0405, 0x0407, 0x0408) for i in range(3)},
    **{(0x0403, i): 100 for i in range(3)},  # PressureMeasurement: hPa -> Pa
    **{(0x0404, i): 0.1 for i in range(3)},  # FlowMeasurement
    (0x040C, 0x0000): 1e6,  # CarbonMonoxide: fraction -> ppm
    (0x040D, 0x0000): 1e6,  # CarbonDioxide: fraction -> ppm
}

ZONE_STATUS = (0x0500, 0x0002)  # IasZone.zone_status
ZONE_TYPE = 0x0001  # IasZone.zone_type
# IasZone.zone_type -> what its alarm means
ZONE_NAMES: dict[int, str] = {
    0x000D: "motion",
    0x0015: "door_open",
    0x0028: "smoke",
    0x002A: "leak",
    0x002B: "carbon_monoxide",
    0x002D: "vibration",
    0x0226: "glass_break",
}
ILLUMINANCE = (0x0400, 0x0000)  # IlluminanceMeasurement.measured_value, logarithmic

# (cluster_id, attribute_id) of a bitmap that is one yes/no reading -> the bits that make it a yes.
BITMAP_READINGS: dict[tuple[int, int], int] = {
    ZONE_STATUS: 0b11,  # alarm 1 or 2
    (0x0406, 0x0000): 0b1,  # OccupancySensing.occupancy
}


def resolve_metadata_bounds(
    cluster_id: int,
    attribute_id: int,
    get_value,
    default_min,
    default_max,
) -> tuple[Any, Any, list[int]]:
    """Metadata priority 1: override a parameter's min/max with the device's own limit attributes'
    runtime VALUES. ``get_value(attr_id)`` returns the cached sibling value (or None if the device
    doesn't report it). Returns ``(min, max, missing)`` where ``missing`` lists the expected source
    attribute ids that had no value — the caller warns so a quirk / omitted limit surfaces in logs."""
    source = METADATA_SOURCES.get((cluster_id, attribute_id))
    if source is None:
        return default_min, default_max, []
    min_v, max_v = default_min, default_max
    missing: list[int] = []
    for attr_id, is_min in ((source.min_attr, True), (source.max_attr, False)):
        if attr_id is None:
            continue
        resolved = get_value(attr_id)
        if resolved is not None:
            if is_min:
                min_v = resolved
            else:
                max_v = resolved
        else:
            missing.append(attr_id)
    return min_v, max_v, missing


# (cluster_id, attribute_id) -> ParameterUnit
ATTRIBUTE_UNITS: dict[tuple[int, int], ParameterUnit] = {
    # -------------------------
    # General
    # -------------------------
    # Level Control (0x0008)
    (0x0008, 0x0000): ParameterUnit.percentage,  # current_level
    (0x0008, 0x0011): ParameterUnit.percentage,  # on_level
    (0x0008, 0x0014): ParameterUnit.percentage,  # default_move_rate
    (0x0008, 0x4000): ParameterUnit.percentage,  # start_up_current_level
    # -------------------------
    # Lighting (0x0300)
    # -------------------------
    # Color Control (0x0300)
    (0x0300, 0x0000): ParameterUnit.arcdegree,  # current_hue
    (0x0300, 0x0001): ParameterUnit.percentage,  # current_saturation
    (0x0300, 0x0007): ParameterUnit.mired,  # color_temperature_mireds
    (0x0300, 0x4010): ParameterUnit.plain,  # color_temp_physical_min_mireds
    (0x0300, 0x4011): ParameterUnit.plain,  # color_temp_physical_max_mireds
    (0x0300, 0x4012): ParameterUnit.plain,  # couple_color_temp_to_level_min_mireds
    (0x0300, 0x4013): ParameterUnit.plain,  # start_up_color_temperature
    # -------------------------
    # Measurement & Sensing
    # -------------------------
    # Illuminance Measurement (0x0400)
    (0x0400, 0x0000): ParameterUnit.lux,
    (0x0400, 0x0001): ParameterUnit.lux,
    (0x0400, 0x0002): ParameterUnit.lux,
    # Temperature Measurement (0x0402)
    (0x0402, 0x0000): ParameterUnit.celsius,
    (0x0402, 0x0001): ParameterUnit.celsius,
    (0x0402, 0x0002): ParameterUnit.celsius,
    (0x0402, 0x0010): ParameterUnit.celsius,  # tolerance
    # Pressure Measurement (0x0403)
    (0x0403, 0x0000): ParameterUnit.pascal,  # hPa — nearest in enum
    (0x0403, 0x0001): ParameterUnit.pascal,
    (0x0403, 0x0002): ParameterUnit.pascal,
    (0x0403, 0x0010): ParameterUnit.pascal,
    (0x0403, 0x0011): ParameterUnit.pascal,
    (0x0403, 0x0012): ParameterUnit.pascal,
    # Flow Measurement (0x0404)
    (0x0404, 0x0000): ParameterUnit.m3h,  # flow, m³/h
    (0x0404, 0x0001): ParameterUnit.mps,
    (0x0404, 0x0002): ParameterUnit.mps,
    # Relative Humidity (0x0405)
    (0x0405, 0x0000): ParameterUnit.percentage,
    (0x0405, 0x0001): ParameterUnit.percentage,
    (0x0405, 0x0002): ParameterUnit.percentage,
    (0x0405, 0x0010): ParameterUnit.percentage,
    # Leaf Wetness (0x0407)
    (0x0407, 0x0000): ParameterUnit.percentage,
    (0x0407, 0x0001): ParameterUnit.percentage,
    (0x0407, 0x0002): ParameterUnit.percentage,
    # Soil Moisture (0x0408)
    (0x0408, 0x0000): ParameterUnit.percentage,
    (0x0408, 0x0001): ParameterUnit.percentage,
    (0x0408, 0x0002): ParameterUnit.percentage,
    # Wind Speed (0x040C)
    (0x040C, 0x0000): ParameterUnit.mps,
    (0x040C, 0x0001): ParameterUnit.mps,
    (0x040C, 0x0002): ParameterUnit.mps,
    # Carbon Monoxide (0x040A)
    (0x040A, 0x0000): ParameterUnit.ppm,
    (0x040A, 0x0001): ParameterUnit.ppm,
    (0x040A, 0x0002): ParameterUnit.ppm,
    # Carbon Dioxide / TVOC (0x040D)
    (0x040D, 0x0000): ParameterUnit.ppm,
    (0x040D, 0x0001): ParameterUnit.ppm,
    (0x040D, 0x0002): ParameterUnit.ppm,
    # PM2.5 (0x042A)
    (0x042A, 0x0000): ParameterUnit.ugm3,  # PM2.5, µg/m³
    (0x042A, 0x0001): ParameterUnit.ppm,
    (0x042A, 0x0002): ParameterUnit.ppm,
    # Electrical Conductivity (0x040B)
    (0x040B, 0x0000): ParameterUnit.plain,  # µS/cm — not in enum
    # -------------------------
    # HVAC
    # -------------------------
    # Thermostat (0x0201)
    (0x0201, 0x0000): ParameterUnit.celsius,  # local_temperature
    (0x0201, 0x0001): ParameterUnit.celsius,  # outdoor_temperature
    (0x0201, 0x0003): ParameterUnit.celsius,  # abs_min_heat_setpoint_limit
    (0x0201, 0x0004): ParameterUnit.celsius,  # abs_max_heat_setpoint_limit
    (0x0201, 0x0005): ParameterUnit.celsius,  # abs_min_cool_setpoint_limit
    (0x0201, 0x0006): ParameterUnit.celsius,  # abs_max_cool_setpoint_limit
    (0x0201, 0x0007): ParameterUnit.percentage,  # pi_cooling_demand
    (0x0201, 0x0008): ParameterUnit.percentage,  # pi_heating_demand
    (0x0201, 0x0010): ParameterUnit.celsius,  # local_temperature_calibration
    (0x0201, 0x0011): ParameterUnit.celsius,  # occupied_cooling_setpoint
    (0x0201, 0x0012): ParameterUnit.celsius,  # occupied_heating_setpoint
    (0x0201, 0x0013): ParameterUnit.celsius,  # unoccupied_cooling_setpoint
    (0x0201, 0x0014): ParameterUnit.celsius,  # unoccupied_heating_setpoint
    (0x0201, 0x0015): ParameterUnit.celsius,  # min_heat_setpoint_limit
    (0x0201, 0x0016): ParameterUnit.celsius,  # max_heat_setpoint_limit
    (0x0201, 0x0017): ParameterUnit.celsius,  # min_cool_setpoint_limit
    (0x0201, 0x0018): ParameterUnit.celsius,  # max_cool_setpoint_limit
    (0x0201, 0x0019): ParameterUnit.celsius,  # min_setpoint_dead_band
    # -------------------------
    # Electrical Measurement (0x0B04)
    # -------------------------
    (0x0B04, 0x0304): ParameterUnit.hertz,  # ac_frequency
    (0x0B04, 0x0305): ParameterUnit.hertz,  # ac_frequency_min
    (0x0B04, 0x0306): ParameterUnit.hertz,  # ac_frequency_max
    (0x0B04, 0x0505): ParameterUnit.volt,  # rms_voltage
    (0x0B04, 0x0506): ParameterUnit.volt,  # rms_voltage_min
    (0x0B04, 0x0507): ParameterUnit.volt,  # rms_voltage_max
    (0x0B04, 0x0508): ParameterUnit.ampere,  # rms_current
    (0x0B04, 0x0509): ParameterUnit.ampere,  # rms_current_min
    (0x0B04, 0x050A): ParameterUnit.ampere,  # rms_current_max
    (0x0B04, 0x050B): ParameterUnit.watt,  # active_power
    (0x0B04, 0x050C): ParameterUnit.watt,  # active_power_min
    (0x0B04, 0x050D): ParameterUnit.watt,  # active_power_max
    (0x0B04, 0x050E): ParameterUnit.watt,  # reactive_power
    (0x0B04, 0x050F): ParameterUnit.watt,  # apparent_power (VA → watt approximation)
    (0x0B04, 0x0510): ParameterUnit.percentage,  # power_factor
    (0x0B04, 0x0605): ParameterUnit.volt,  # phase_b rms_voltage
    (0x0B04, 0x0608): ParameterUnit.ampere,  # phase_b rms_current
    (0x0B04, 0x060B): ParameterUnit.watt,  # phase_b active_power
    (0x0B04, 0x0705): ParameterUnit.volt,  # phase_c rms_voltage
    (0x0B04, 0x0708): ParameterUnit.ampere,  # phase_c rms_current
    (0x0B04, 0x070B): ParameterUnit.watt,  # phase_c active_power
    # -------------------------
    # Metering (0x0702)
    # -------------------------
    (0x0702, 0x0000): ParameterUnit.kwh,  # current_summation_delivered
    (0x0702, 0x0001): ParameterUnit.joule,  # current_summation_received
    (0x0702, 0x0002): ParameterUnit.joule,  # current_max_demand_delivered
    (0x0702, 0x0003): ParameterUnit.joule,  # current_max_demand_received
    (0x0702, 0x0400): ParameterUnit.watt,  # instantaneous_demand
    (0x0702, 0x0200): ParameterUnit.joule,  # current_day_consumption_delivered
    (0x0702, 0x0201): ParameterUnit.joule,  # previous_day_consumption_delivered
    # -------------------------
    # Closures
    # -------------------------
    # Window Covering (0x0102)
    (0x0102, 0x0008): ParameterUnit.percentage,  # current_position_lift_percentage
    (0x0102, 0x0009): ParameterUnit.percentage,  # current_position_tilt_percentage
    (0x0102, 0x000E): ParameterUnit.percentage,  # current_position_lift_percent100ths
    (0x0102, 0x000F): ParameterUnit.percentage,  # current_position_tilt_percent100ths
    # -------------------------
    # Device Temperature (0x0002)
    # -------------------------
    (0x0002, 0x0000): ParameterUnit.celsius,  # current_temperature
    (0x0002, 0x0001): ParameterUnit.celsius,  # min_temp_experienced
    (0x0002, 0x0002): ParameterUnit.celsius,  # max_temp_experienced
    (0x0002, 0x0010): ParameterUnit.celsius,  # low_temp_threshold
    (0x0002, 0x0011): ParameterUnit.celsius,  # high_temp_threshold
    # -------------------------
    # Power Configuration (0x0001)
    # -------------------------
    (0x0001, 0x0000): ParameterUnit.volt,  # mains_voltage
    (0x0001, 0x0001): ParameterUnit.hertz,  # mains_frequency
    (0x0001, 0x0010): ParameterUnit.volt,  # mains_voltage_min_threshold
    (0x0001, 0x0011): ParameterUnit.volt,  # mains_voltage_max_threshold
    (0x0001, 0x0020): ParameterUnit.volt,  # battery_voltage
    (0x0001, 0x0021): ParameterUnit.percentage,  # battery_percentage_remaining
}

# (cluster_id, attribute_id) -> min_step
ATTRIBUTE_MIN_STEP: dict[tuple[int, int], int | float] = {
    # Level Control (0x0008)
    (0x0008, 0x0000): 1,  # current_level
    # Color Control (0x0300)
    (0x0300, 0x0000): 1,  # current_hue
    (0x0300, 0x0001): 1,  # current_saturation
    (0x0300, 0x0007): 1,  # color_temperature_mireds
    # Thermostat (0x0201)
    (0x0201, 0x0010): 0.1,  # local_temperature_calibration
    (0x0201, 0x0011): 0.5,  # occupied_cooling_setpoint
    (0x0201, 0x0012): 0.5,  # occupied_heating_setpoint
    (0x0201, 0x0013): 0.5,  # unoccupied_cooling_setpoint
    (0x0201, 0x0014): 0.5,  # unoccupied_heating_setpoint
    # Temperature Measurement (0x0402)
    (0x0402, 0x0000): 0.01,  # resolution 0.01°C в ZCL
    # Relative Humidity (0x0405)
    (0x0405, 0x0000): 0.01,  # resolution 0.01%
    # Pressure Measurement (0x0403)
    (0x0403, 0x0000): 0.1,
    # Window Covering (0x0102)
    (0x0102, 0x0008): 1,
    (0x0102, 0x0009): 1,
    # Electrical Measurement (0x0B04)
    (0x0B04, 0x0505): 0.1,  # rms_voltage
    (0x0B04, 0x0508): 0.01,  # rms_current
    (0x0B04, 0x050B): 0.1,  # active_power
    # Metering (0x0702)
    (0x0702, 0x0000): 0.001,  # kWh
    (0x0702, 0x0400): 1,  # instantaneous_demand W
}


def get_unit(cluster_id: int, attribute_id: int) -> ParameterUnit:
    return ATTRIBUTE_UNITS.get((cluster_id, attribute_id), ParameterUnit.plain)


def get_min_step(cluster_id: int, attribute_id: int) -> int | float | None:
    return ATTRIBUTE_MIN_STEP.get((cluster_id, attribute_id))
