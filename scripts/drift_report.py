"""Periodic drift report: what moved between the Lab, the pinned official specs and the API.

Usage::

    python scripts/drift_report.py --api ../api --out var/drift-report.md
    python scripts/drift_report.py --offline          # no network: pinned files and Lab only

Checks, per provider (exit 1 when any check reports an error):

- **Channex**: the published OpenAPI (docs.channex.io, public documentation only) against the
  pinned copy in ``contracts/reference/channex/openapi/``, per operation. A change to an
  operation the contract lists is an error; other changes are warnings. Skipped with
  ``--offline``.
- **Alloggiati**: the pinned WSDL against its ``sources.json`` hash, against the copy vendored in
  the API (with ``--api``), and its operations against the WSDL the Lab serves.
- **API surface** (with ``--api``): ``scripts/check_api_surface.py`` (Channex and Stripe calls
  of the API against the contracts and the Lab routes).

It never calls a provider API or a test environment: those calls need the CEO's explicit
approval (STA-12 (d)).
"""

import argparse
import hashlib
import importlib.util
import json
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = ROOT / "contracts" / "reference"
CHANNEX_SPECS = REFERENCE / "channex" / "openapi"
ALLOGGIATI_WSDL = REFERENCE / "alloggiatiweb" / "wsdl"
HTTP_METHODS = {"get", "post", "put", "patch", "delete"}
WSDL_NS = "{http://schemas.xmlsoap.org/wsdl/}"


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@dataclass
class Section:
    title: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


# -- Channex -----------------------------------------------------------------------------------


def openapi_operations(documents: dict[str, str]) -> dict[tuple[str, str], str]:
    """``(METHOD, path)`` -> SHA-256 of the operation, over every document."""
    operations = {}
    for text in documents.values():
        spec = json.loads(text)
        for path, items in spec.get("paths", {}).items():
            for method, operation in items.items():
                if method in HTTP_METHODS:
                    digest = json.dumps(operation, sort_keys=True).encode()
                    operations[(method.upper(), path)] = hashlib.sha256(digest).hexdigest()
    return operations


def openapi_components(documents: dict[str, str]) -> dict[str, str]:
    components = {}
    for name, text in documents.items():
        for kind, items in json.loads(text).get("components", {}).items():
            for key, value in items.items():
                digest = json.dumps(value, sort_keys=True).encode()
                components[f"{name}#{kind}/{key}"] = hashlib.sha256(digest).hexdigest()
    return components


def channex_section(offline: bool) -> Section:
    section = Section("Channex: published OpenAPI vs pinned copy")
    manifest = json.loads((CHANNEX_SPECS / "sources.json").read_text())
    section.notes.append(f"pinned at {manifest['retrieved_at']}")
    if offline:
        section.notes.append("skipped (--offline)")
        return section
    pinned = {d["file"]: (CHANNEX_SPECS / d["file"]).read_text() for d in manifest["documents"]}
    try:
        published, _ = load_script("official_specs").channex_snapshot()
    except OSError as error:
        section.errors.append(f"could not download the published spec: {error}")
        return section
    check = load_script("check_api_surface")
    contract = yaml.safe_load((REFERENCE / "channex" / "consumed-surface.yaml").read_text())
    consumed = {(op["method"], check.normalize(op["path"])) for op in contract["operations"]}

    before, after = openapi_operations(pinned), openapi_operations(published)
    for key in sorted(set(before) | set(after)):
        if before.get(key) == after.get(key):
            continue
        change = "removed" if key not in after else "added" if key not in before else "changed"
        label = f"{key[0]} {key[1]} {change}"
        if (key[0], check.normalize(key[1])) in consumed:
            section.errors.append(f"{label} (the Lab simulates it)")
        else:
            section.warnings.append(label)
    old_components, new_components = openapi_components(pinned), openapi_components(published)
    moved = sorted(
        k
        for k in set(old_components) | set(new_components)
        if old_components.get(k) != new_components.get(k)
    )
    if moved:
        section.warnings.append(f"{len(moved)} shared schemas changed: {', '.join(moved[:10])}")
    if section.errors or section.warnings:
        section.notes.append(
            "refresh: python scripts/official_specs.py channex "
            "--out contracts/reference/channex/openapi"
        )
    return section


# -- Alloggiati --------------------------------------------------------------------------------


def wsdl_operations(text: str) -> set[str]:
    root = ET.fromstring(text.encode())
    return {
        operation.get("name")
        for port_type in root.iter(f"{WSDL_NS}portType")
        for operation in port_type.iter(f"{WSDL_NS}operation")
    }


def alloggiati_section(api: Path | None) -> Section:
    section = Section("Alloggiati: pinned WSDL vs API copy and Lab WSDL")
    manifest = json.loads((ALLOGGIATI_WSDL / "sources.json").read_text())
    raw = (ALLOGGIATI_WSDL / manifest["file"]).read_bytes()
    pinned = raw.decode("utf-8-sig")
    digest = hashlib.sha256(raw).hexdigest()
    if digest != manifest["sha256"]:
        section.errors.append("pinned WSDL does not match the SHA-256 in sources.json")
    if api is not None:
        vendored = api / "integrations" / "compliance" / "alloggiati" / "wsdl" / "service.wsdl"
        if not vendored.is_file():
            section.warnings.append(f"the API has no vendored WSDL at {vendored}")
        elif hashlib.sha256(vendored.read_bytes()).hexdigest() != digest:
            section.errors.append("the API's vendored WSDL differs from the one pinned in the Lab")

    sys.path.insert(0, str(ROOT / "src"))
    from provider_lab.providers.alloggiati.service import _wsdl

    official, lab = wsdl_operations(pinned), wsdl_operations(_wsdl("http://provider-lab"))
    for name in sorted(lab - official):
        section.errors.append(f"the Lab serves operation {name}, absent from the official WSDL")
    section.notes.append(
        f"{len(lab & official)} of {len(official)} official operations served by the Lab"
    )
    return section


# -- API surface -------------------------------------------------------------------------------


def surface_sections(api: Path) -> list[Section]:
    sections = []
    for report in load_script("check_api_surface").run(api):
        section = Section(f"API surface: {report.provider}")
        section.errors = list(report.errors)
        section.warnings = list(report.warnings)
        section.notes.append(
            f"{len(report.matched)} simulated, {len(report.not_simulated)} known gaps"
        )
        sections.append(section)
    return sections


def markdown(sections: list[Section]) -> str:
    lines = ["# Provider Lab drift report", ""]
    errors = sum(len(s.errors) for s in sections)
    warnings = sum(len(s.warnings) for s in sections)
    lines += [f"{errors} errors, {warnings} warnings", ""]
    for section in sections:
        lines.append(f"## {section.title}")
        lines += [f"- {note}" for note in section.notes]
        for title, items in (("Errors", section.errors), ("Warnings", section.warnings)):
            if items:
                lines += ["", f"### {title}", *[f"- {item}" for item in items]]
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--api", type=Path, help="Stay.Tips API checkout (main)")
    parser.add_argument("--offline", action="store_true", help="skip the published specs")
    parser.add_argument("--out", type=Path, help="write the markdown report here too")
    args = parser.parse_args()
    sections = [channex_section(args.offline), alloggiati_section(args.api)]
    if args.api is not None:
        sections += surface_sections(args.api)
    report = markdown(sections)
    print(report)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report)
    return 1 if any(section.errors for section in sections) else 0


if __name__ == "__main__":
    sys.exit(main())
