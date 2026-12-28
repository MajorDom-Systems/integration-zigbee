from conftest import wait_for

from majordom_zigbee.product import picture_url


def test_a_model_id_finds_its_picture():
    url = picture_url("lumi.sensor_magnet.aq2", "LUMI")
    assert url == "https://www.zigbee2mqtt.io/images/devices/MCCGQ11LM.png"


def test_a_shared_model_id_finds_the_manufacturers_own_picture():
    assert picture_url("TS0601", "_TZ3000_uim07oem") == "https://www.zigbee2mqtt.io/images/devices/TS0601_switch.png"


def test_an_unknown_model_has_no_picture():
    assert picture_url("no.such.model", "ACME") is None
    assert picture_url(None, None) is None


async def test_a_discovery_carries_the_product_identity(zigbee, monkeypatch):
    controller, output, _repo, _app = zigbee
    monkeypatch.setattr("zigpy.device.Device.model", property(lambda _: "lumi.sensor_magnet.aq2"))
    monkeypatch.setattr("zigpy.device.Device.manufacturer", property(lambda _: "LUMI"))
    await controller.start_pairing_window(5)

    await wait_for(lambda: bool(output.received_discoveries))
    discovery = output.received_discoveries[-1]
    assert discovery.device_manufacturer == "LUMI"
    assert discovery.product is not None
    assert discovery.product.namespace == "zigbee"
    assert discovery.product.model == "lumi.sensor_magnet.aq2"
    assert discovery.product.vendor_id == f"0x{4174:04X}"
    assert discovery.product.image_url == "https://www.zigbee2mqtt.io/images/devices/MCCGQ11LM.png"
