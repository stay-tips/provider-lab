"""Snapshot the official provider specifications pinned by the Lab.

Usage::

    python scripts/official_specs.py channex --out contracts/reference/channex/openapi
    python scripts/official_specs.py channex --check     # exit 1 when the published spec moved
    python scripts/official_specs.py channex-docs --out contracts/reference/channex/docs
    python scripts/official_specs.py channex-docs --check

Channex publishes its API reference on docs.channex.io as GitBook pages; each operation page
embeds an OpenAPI 3.1 fragment (``Channex.io — Channels``, ``— Properties``, ``— Public API``).
This script downloads the pages listed in the public ``llms.txt`` index, merges the fragments of
each title into one document and writes them with a ``sources.json`` manifest (page URLs,
retrieval date, SHA-256 of every document).

It reads only public documentation. It never calls a provider API or a test environment: those
calls need the CEO's explicit approval (see contracts/reference/README.md).
"""

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
import urllib.request
from pathlib import Path

CHANNEX_INDEX = "https://docs.channex.io/llms.txt"
CHANNEX_PAGE = re.compile(
    r"https://docs\.channex\.io/(?:api-v\.1-documentation|channel-api-examples)/[^)\s]+\.md"
)
#: Documentation pages pinned as Markdown (STA-54): the whole API v1 reference, the channel
#: examples and mapping guides for the OTAs Stay.Tips uses, the staging test-account guides and
#: the app pages for channels, inventory, properties and rooms.
CHANNEX_DOC_PAGE = re.compile(
    r"https://docs\.channex\.io/(?:api-v\.1-documentation/[^)\s]+"
    r"|channel-api-examples/(?:booking\.com|airbnb)"
    r"|channel-mapping-guides/(?:booking\.com|airbnb|vrbo)"
    r"|guides/test-accounts?-for-[^)\s]+"
    r"|application-documentation/(?:channels|inventory|properties-and-groups|rooms)-management)"
    r"\.md"
)
FRAGMENT = re.compile(r"`{3,4}json\n(\{\"openapi\".*?)\n`{3,4}", re.S)
USER_AGENT = "provider-lab-spec-snapshot/1.0"


def fetch(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8")


def slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.split("—")[-1].strip().lower()).strip("-")


def merge_fragments(pages: dict[str, str]) -> tuple[dict[str, dict], dict[str, list[str]]]:
    """One OpenAPI document per title, and the pages each one was assembled from."""
    specs: dict[str, dict] = {}
    origins: dict[str, list[str]] = {}
    for url in sorted(pages):
        for block in FRAGMENT.findall(pages[url]):
            fragment = json.loads(block)
            title = fragment["info"]["title"]
            merged = specs.setdefault(
                title,
                {
                    "openapi": fragment["openapi"],
                    "info": fragment["info"],
                    "servers": fragment.get("servers", []),
                    "tags": [],
                    "paths": {},
                    "components": {},
                },
            )
            for tag in fragment.get("tags", []):
                if tag not in merged["tags"]:
                    merged["tags"].append(tag)
            for path, operations in fragment.get("paths", {}).items():
                merged["paths"].setdefault(path, {}).update(operations)
            for kind, items in fragment.get("components", {}).items():
                merged["components"].setdefault(kind, {}).update(items)
            if url not in origins.setdefault(title, []):
                origins[title].append(url)
    return specs, origins


def channex_snapshot() -> tuple[dict[str, str], dict]:
    index = fetch(CHANNEX_INDEX)
    urls = sorted(set(CHANNEX_PAGE.findall(index)))
    pages = {url: fetch(url) for url in urls}
    specs, origins = merge_fragments(pages)
    files: dict[str, str] = {}
    documents = []
    for title in sorted(specs):
        name = f"channex-{slug(title)}.openapi.json"
        text = json.dumps(specs[title], indent=1, sort_keys=True, ensure_ascii=False) + "\n"
        files[name] = text
        documents.append(
            {
                "file": name,
                "title": title,
                "published_version": specs[title]["info"].get("version"),
                "operations": sum(
                    1
                    for operations in specs[title]["paths"].values()
                    for method in operations
                    if method in {"get", "post", "put", "patch", "delete"}
                ),
                "sha256": hashlib.sha256(text.encode()).hexdigest(),
                "source_pages": origins[title],
            }
        )
    manifest = {
        "provider": "channex",
        "kind": "openapi-3.1 fragments embedded in the official documentation pages",
        "source_index": CHANNEX_INDEX,
        "retrieved_at": dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat(),
        "note": (
            "Channex publishes every fragment with info.version 0.0.0, so the retrieval date "
            "and the SHA-256 are the effective version of each document."
        ),
        "documents": documents,
    }
    return files, manifest


def channex_docs_snapshot() -> tuple[dict[str, str], dict]:
    index = fetch(CHANNEX_INDEX)
    urls = sorted(set(CHANNEX_DOC_PAGE.findall(index)))
    files = {"llms.txt": index}
    documents = []
    for url in urls:
        name = url.removeprefix("https://docs.channex.io/").replace("/", "__")
        files[name] = fetch(url)
    for name in sorted(files):
        url = CHANNEX_INDEX if name == "llms.txt" else (
            "https://docs.channex.io/" + name.replace("__", "/"))
        data = files[name].encode()
        documents.append({"file": name, "url": url, "sha256": hashlib.sha256(data).hexdigest(),
                          "bytes": len(data)})
    manifest = {
        "provider": "channex",
        "kind": "official documentation pages (GitBook Markdown export)",
        "source_index": CHANNEX_INDEX,
        "retrieved_at": dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat(),
        "documents": documents,
    }
    return files, manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("provider", choices=["channex", "channex-docs"])
    parser.add_argument("--out", type=Path, default=Path("contracts/reference/channex/openapi"))
    parser.add_argument(
        "--check",
        action="store_true",
        help="compare the published spec with the pinned one instead of writing it",
    )
    args = parser.parse_args()
    if args.provider == "channex-docs":
        if args.out == Path("contracts/reference/channex/openapi"):
            args.out = Path("contracts/reference/channex/docs")
        files, manifest = channex_docs_snapshot()
    else:
        files, manifest = channex_snapshot()
    if args.check:
        pinned = json.loads((args.out / "sources.json").read_text())
        pinned_hashes = {d["file"]: d["sha256"] for d in pinned["documents"]}
        current_hashes = {d["file"]: d["sha256"] for d in manifest["documents"]}
        changed = sorted(
            name
            for name in set(pinned_hashes) | set(current_hashes)
            if pinned_hashes.get(name) != current_hashes.get(name)
        )
        print(json.dumps({"changed": changed, "pinned_at": pinned["retrieved_at"]}, indent=1))
        return 1 if changed else 0
    args.out.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (args.out / name).write_text(text)
    (args.out / "sources.json").write_text(json.dumps(manifest, indent=1) + "\n")
    print(json.dumps([{k: d[k] for k in ("file", "operations")} for d in manifest["documents"]]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
