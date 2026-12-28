import json
from functools import cache
from pathlib import Path
from urllib.parse import quote

from majordom_integration_sdk import ProductIdentity
from zigpy.device import Device as ZPDevice

# Built by scripts/build_z2m_images.py from zigbee-herdsman-converters
_PICTURES = Path(__file__).with_name("z2m_images.json")


@cache
def _pictures() -> dict[str, str | dict[str, str]]:
    return json.loads(_PICTURES.read_text())


def picture_url(model: str | None, manufacturer: str | None) -> str | None:
    """The zigbee2mqtt.io picture of the model, the manufacturer's own first (Tuya and white labels share model ids)."""
    if not (model := (model or "").strip("\0")):
        return None
    match _pictures().get(model):
        case str(picture):
            pass
        case dict(by_manufacturer):
            picture = by_manufacturer.get(manufacturer or "") or by_manufacturer.get("")
        case _:
            picture = None
    return f"https://www.zigbee2mqtt.io/images/devices/{quote(picture)}.png" if picture else None


def product_identity(device: ZPDevice) -> ProductIdentity:
    return ProductIdentity(
        namespace="zigbee",
        vendor_id=f"0x{device.manufacturer_id:04X}" if device.manufacturer_id is not None else None,
        model=device.model,
        manufacturer=device.manufacturer,
        image_url=picture_url(device.model, device.manufacturer),
    )
