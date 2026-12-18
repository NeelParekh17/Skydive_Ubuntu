#!/usr/bin/env python3
"""Emit a CycloneDX 1.5 JSON SBOM for Skydive Ubuntu using Python stdlib only."""

from __future__ import annotations

import datetime as dt
import importlib.metadata as meta
import json
import sys
import tomllib
import uuid
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    proj = pyproject["project"]
    name = str(proj["name"])
    version = str(proj["version"])
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else root / "dist" / f"{name}-{version}-sbom.cdx.json"

    components = []
    seen: set[str] = set()
    for dist in sorted(meta.distributions(), key=lambda d: (d.metadata.get("Name") or "").lower()):
        pkg_name = (dist.metadata.get("Name") or "").strip()
        pkg_ver = (dist.version or "").strip()
        if not pkg_name or pkg_name.lower() == name.lower() or pkg_name.lower() in seen:
            continue
        seen.add(pkg_name.lower())
        comp: dict[str, object] = {
            "type": "library",
            "name": pkg_name,
            "version": pkg_ver,
            "purl": f"pkg:pypi/{pkg_name.lower().replace('_', '-')}@{pkg_ver}",
        }
        lic = (dist.metadata.get("License") or "").strip()
        if lic and len(lic) <= 80 and "\n" not in lic:
            comp["licenses"] = [{"license": {"name": lic}}]
        components.append(comp)

    sbom = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{uuid.uuid4()}",
        "version": 1,
        "metadata": {
            "timestamp": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
            "component": {
                "type": "application",
                "name": name,
                "version": version,
                "licenses": [{"license": {"id": "MIT"}}],
                "purl": f"pkg:pypi/{name}@{version}",
            },
        },
        "components": components,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(sbom, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote CycloneDX 1.5 SBOM with {len(components)} components -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
