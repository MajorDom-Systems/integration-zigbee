import base64
from collections.abc import Callable
from enum import Enum, Flag
from typing import Any
from uuid import UUID

import zigpy.types as t
from majordom_integration_sdk.schemas.parameter import ParameterDataType, ParameterRole
from zigpy.types import EUI64
from zigpy.zcl.foundation import DataTypeId, ZCLAttributeAccess

from .zigbee_spec import ATTRIBUTE_SCALE, BITMAP_READINGS, ILLUMINANCE


class ZigBeeMapper:
    def __init__(
        self,
        device_uuid: Callable[[bytes], UUID],
        parameter_uuid: Callable[[UUID, str], UUID],
    ):
        # The controller's framework UUID generators (see AbstractController). Every Zigbee
        # id — device from its IEEE address, parameters from their endpoint/cluster/attribute
        # path — is derived through these, so a device's parameters are namespaced under the
        # device and stay identical whether built at pairing, on fetch, or from a live report.
        self._device_uuid = device_uuid
        self._parameter_uuid = parameter_uuid

    # -------------------------------------------------------------------------
    # Identity: Zigbee addresses/paths -> MajorDom UUIDs
    # -------------------------------------------------------------------------

    def device_uuid_from_ieee(self, ieee: EUI64) -> UUID:
        return self._device_uuid(bytes(ieee.serialize()))

    def normalize_zigbee_value(self, value: object) -> bool | int | float | str | None:
        """Coerce zigpy wire values to plain python types for the SDK's typed encoder.

        zigpy hands attribute values back as its own types — ``t.Bool`` is an int-enum (NOT a
        python bool), enum8/16 and bitmaps are int-enums, ints/floats/strings are subclasses.
        ``ParameterState`` values are pythonic, so coerce zigpys wire types here — the single
        choke point for both the fetch path and attribute reports. The Hub stores them as JSON:
        the rest (octet strings, EUI64s, lists, structs) becomes base64 of its bytes, the SDK's ``data``.
        """
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, t.Bool):
            return bool(value)
        if isinstance(value, Enum | Flag):
            return int(value.value)  # zigpy ZCL enums/bitmaps are int-based
        if isinstance(value, int):
            return int(value)
        if isinstance(value, float):
            return float(value)
        if isinstance(value, str):
            return str(value)
        if isinstance(value, bytes | bytearray):
            return base64.b64encode(value).decode()  # an octet string's payload
        if isinstance(value, t.FixedList | t.List | t.LVList | t.Struct):
            return base64.b64encode(value.serialize()).decode()
        return str(value)

    def attribute_value(self, cluster_id: int, attribute_id: int, raw: object) -> bool | int | float | str | None:
        """An attribute's value in its parameter's unit, for a fetch and a report alike."""
        value = self.normalize_zigbee_value(raw)
        if isinstance(value, bool) or not isinstance(value, int | float):
            return value
        key = (cluster_id, attribute_id)
        if (bits := BITMAP_READINGS.get(key)) is not None:
            return bool(int(value) & bits)
        if key == ILLUMINANCE:  # 0 is too dark to measure
            return round(10 ** ((value - 1) / 10000), 1) if value else 0
        if (scale := ATTRIBUTE_SCALE.get(key)) is not None:
            return round(value * scale, 4)
        return value

    def attribute_wire_value(self, cluster_id: int, attribute_id: int, value: Any) -> Any:
        """The reverse of attribute_value, for a write."""
        scale = ATTRIBUTE_SCALE.get((cluster_id, attribute_id))
        if scale is None or isinstance(value, bool) or not isinstance(value, int | float):
            return value
        return round(value / scale)

    def attribute_parameter_uuid(self, physical_id: UUID, endpoint_id: int, cluster_id: int, attribute_id: int) -> UUID:
        return self._parameter_uuid(physical_id, f"attribute_{endpoint_id}/{cluster_id}/{attribute_id}")

    def command_parameter_uuid(self, physical_id: UUID, endpoint_id: int, cluster_id: int, command_id: int) -> UUID:
        return self._parameter_uuid(physical_id, f"command_{endpoint_id}/{cluster_id}/{command_id}")

    def command_field_uuid(
        self, physical_id: UUID, endpoint_id: int, cluster_id: int, command_id: int, field_index: int
    ) -> UUID:
        return self._parameter_uuid(physical_id, f"field_{endpoint_id}/{cluster_id}/{command_id}/{field_index}")

    # -------------------------------------------------------------------------
    # Value / type conversions
    # -------------------------------------------------------------------------

    def convert_eui64_to_str(self, data: EUI64) -> str:
        return EUI64.__str__(data)

    def convert_str_to_eui64(self, data: str | None) -> EUI64:
        # Same as device_uuid_from_ieee: the domain field is Optional but must be present here.
        if data is None:
            raise ValueError("Zigbee device is missing its IEEE address")
        return EUI64.convert(data)

    def parse_zigbee_attribute_access(self, access) -> ParameterRole:
        can_read = bool(access & ZCLAttributeAccess.Read)
        can_write = bool(access & ZCLAttributeAccess.Write)

        if can_write:
            return ParameterRole.control

        if can_read:
            return ParameterRole.sensor

        return ParameterRole.event

    def parse_zigbee_data_type(self, zcl_type: int | type) -> ParameterDataType:
        if isinstance(zcl_type, type):
            if issubclass(zcl_type, t.Bool):
                zcl_type = DataTypeId.bool_
            elif issubclass(zcl_type, Flag):
                zcl_type = DataTypeId.map8
            elif issubclass(zcl_type, Enum):
                zcl_type = DataTypeId.enum8
            elif issubclass(zcl_type, t.FixedIntType):
                zcl_type = DataTypeId.uint8
            elif issubclass(zcl_type, float):
                zcl_type = DataTypeId.single
            else:
                zcl_type = DataTypeId.nodata

        type_id = DataTypeId(zcl_type)

        if type_id in {DataTypeId.unk, DataTypeId.nodata}:
            return ParameterDataType.none
        # DataTypeId, not DataType — zigpy 2.0's DataType.bool_ is a rich descriptor that never
        # equals a DataTypeId, which silently sent every bool attribute to the `none` fallthrough.
        if type_id == DataTypeId.bool_:
            return ParameterDataType.bool
        if type_id in {DataTypeId.enum8, DataTypeId.enum16}:
            return ParameterDataType.enum
        if type_id in {DataTypeId.string, DataTypeId.string16}:
            return ParameterDataType.string
        if type_id in {DataTypeId.semi, DataTypeId.single, DataTypeId.double}:
            return ParameterDataType.decimal
        if type_id in {
            DataTypeId.uint8,
            DataTypeId.uint16,
            DataTypeId.uint24,
            DataTypeId.uint32,
            DataTypeId.uint40,
            DataTypeId.uint48,
            DataTypeId.uint56,
            DataTypeId.uint64,
            DataTypeId.int8,
            DataTypeId.int16,
            DataTypeId.int24,
            DataTypeId.int32,
            DataTypeId.int40,
            DataTypeId.int48,
            DataTypeId.int56,
            DataTypeId.int64,
            DataTypeId.map8,
            DataTypeId.map16,
            DataTypeId.map24,
            DataTypeId.map32,
            DataTypeId.map40,
            DataTypeId.map48,
            DataTypeId.map56,
            DataTypeId.map64,
            DataTypeId.ToD,
            DataTypeId.date,
            DataTypeId.UTC,
            DataTypeId.clusterId,
            DataTypeId.attribId,
            DataTypeId.bacOID,
        }:
            return ParameterDataType.integer
        if type_id in {
            DataTypeId.data8,
            DataTypeId.data16,
            DataTypeId.data24,
            DataTypeId.data32,
            DataTypeId.data40,
            DataTypeId.data48,
            DataTypeId.data56,
            DataTypeId.data64,
            DataTypeId.octstr,
            DataTypeId.octstr16,
            DataTypeId.array,
            DataTypeId.struct,
            DataTypeId.set,
            DataTypeId.bag,
            DataTypeId.EUI64,
            DataTypeId.key128,
        }:
            return ParameterDataType.data

        return ParameterDataType.none
