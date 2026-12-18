#!/usr/bin/env python3
"""Build ``majordom_zigbee/z2m_images.json``: the zigbee2mqtt.io picture of a device by its Zigbee model id and
manufacturer name.

DEV / BUILD TOOL — needs ``node`` and ``npm`` on PATH and network access. zigbee-herdsman-converters (the device
database of zigbee2mqtt) is the data source: its definitions map the model id (and, for Tuya and white labels, the
manufacturer name) to a zigbee2mqtt model, whose picture is https://www.zigbee2mqtt.io/images/devices/<name>.png.
Only models with a published picture are kept.

Table: ``{model_id: picture}`` or ``{model_id: {manufacturer_name: picture, "": picture}}``, ``""`` matching any
manufacturer; ``picture`` is the file name without ``.png``.

Usage:
    python scripts/build_z2m_images.py                      # the latest zigbee-herdsman-converters
    python scripts/build_z2m_images.py --version 26.144.0
"""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
import urllib.request
from pathlib import Path

_OUTPUT = Path(__file__).parent.parent / "majordom_zigbee" / "z2m_images.json"
_IMAGES_TREE = "https://api.github.com/repos/Koenkk/zigbee2mqtt.io/contents/public/images"

# Prints [model_id, manufacturer_name | null, model, base_model | null] per match rule: fingerprints after model ids,
# as they win over them in zigbee-herdsman-converters
_DUMP_JS = """
const zhc = require("zigbee-herdsman-converters");
const definitions = require("zigbee-herdsman-converters/devices/index").default;
const byModelId = [], byFingerprint = [];
for (const raw of definitions) {
    const d = zhc.prepareDefinition(raw);
    for (const id of d.zigbeeModel ?? []) byModelId.push([id, null, d.model, null]);
    for (const f of d.fingerprint ?? []) {
        if (f.modelID) byFingerprint.push([f.modelID, f.manufacturerName ?? null, d.model, null]);
    }
    for (const w of d.whiteLabel ?? []) {
        for (const f of w.fingerprint ?? []) {
            if (f.modelID) byFingerprint.push([f.modelID, f.manufacturerName ?? null, w.model, d.model]);
        }
    }
}
process.stdout.write(JSON.stringify([...byModelId, ...byFingerprint]));
"""


def picture_name(model: str) -> str:
    """As zigbee2mqtt.io names it (docgen/utils.ts getImageName)."""
    for char in "/:' ":
        model = model.replace(char, "-")
    return model


def dump_definitions(version: str) -> list[list[str | None]]:
    with tempfile.TemporaryDirectory() as directory:
        subprocess.run(
            ["npm", "install", "--silent", "--no-audit", "--no-fund", f"zigbee-herdsman-converters@{version}"],
            cwd=directory,
            check=True,
        )
        result = subprocess.run(["node", "-e", _DUMP_JS], cwd=directory, check=True, capture_output=True, text=True)
    return json.loads(result.stdout)


def published_pictures() -> set[str]:
    with urllib.request.urlopen(_IMAGES_TREE) as response:
        devices = next(entry for entry in json.load(response) if entry["name"] == "devices")
    with urllib.request.urlopen(f"{devices['git_url']}") as response:
        tree = json.load(response)
    assert not tree["truncated"]
    return {entry["path"].removesuffix(".png") for entry in tree["tree"] if entry["path"].endswith(".png")}


def build(rows: list[list[str | None]], pictures: set[str]) -> dict[str, str | dict[str, str]]:
    table: dict[str, dict[str, str]] = {}
    for model_id, manufacturer, model, base_model in rows:
        assert model_id is not None and model is not None
        names = [picture_name(model)] + ([picture_name(base_model)] if base_model else [])
        picture = next((name for name in names if name in pictures), None)
        if picture and (model_id := model_id.strip("\0")):
            table.setdefault(model_id, {})[manufacturer or ""] = picture
    return {
        model_id: by_manufacturer[""] if list(by_manufacturer) == [""] else dict(sorted(by_manufacturer.items()))
        for model_id, by_manufacturer in sorted(table.items())
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", default="latest", help="zigbee-herdsman-converters version")
    args = parser.parse_args()
    table = build(dump_definitions(args.version), published_pictures())
    # one model per line: readable diffs
    lines = [f"{json.dumps(key)}:{json.dumps(value, separators=(',', ':'))}" for key, value in table.items()]
    _OUTPUT.write_text("{\n" + ",\n".join(lines) + "\n}\n")
    print(f"{len(table)} models -> {_OUTPUT}")


if __name__ == "__main__":
    main()
