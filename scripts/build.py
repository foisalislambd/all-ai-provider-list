#!/usr/bin/env python3
"""Assemble the published catalog from one file per provider.

Source of truth: data/providers/<slug>.json
Published artifacts (do not edit by hand):
  data/id_map.json          stable slug → id (new slugs get the next id)
  data/providers.json       array of providers, id first, sorted by id
  data/static_models.json   { "providers": { slug: [model ids] } }

IDs are never read from contributor files. Existing ids in data/id_map.json
stay unchanged. New slugs are assigned max(id)+1 in sorted-slug order.

Usage:
    python scripts/build.py
    python scripts/build.py --check   # exit 1 if artifacts are stale (semantic)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROVIDERS_DIR = ROOT / "data" / "providers"
ID_MAP_FILE = ROOT / "data" / "id_map.json"
PROVIDERS_OUT = ROOT / "data" / "providers.json"
STATIC_OUT = ROOT / "data" / "static_models.json"
MODELS_OUT = ROOT / "data" / "models.json"
README_FILE = ROOT / "README.md"

# Fields written into providers.json, in this order. `models` stays only in
# the source file / static_models.json.
PROVIDER_FIELDS = (
    "id",
    "name",
    "slug",
    "aliases",
    "category",
    "website",
    "api_base_url",
    "popular_models",
    "env_variable",
    "openai_compatible",
    "notes",
)


class DuplicateKeyError(ValueError):
    pass


def load_json_no_dup_keys(path: Path):
    def hook(pairs):
        keys = [k for k, _ in pairs]
        dups = [k for k, c in Counter(keys).items() if c > 1]
        if dups:
            raise DuplicateKeyError(f"{path}: duplicate keys {dups}")
        return dict(pairs)

    with path.open(encoding="utf-8") as f:
        return json.load(f, object_pairs_hook=hook)


def atomic_write_text(path: Path, text: str) -> None:
    """Write via a temp file in the same directory + os.replace, so a crash
    mid-write can never leave a truncated artifact behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def dump_json(path: Path, data) -> None:
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    atomic_write_text(path, text)


def load_sources() -> list[dict]:
    files = sorted(p for p in PROVIDERS_DIR.glob("*.json") if p.is_file())
    if not files:
        raise SystemExit("No provider files found under data/providers/*.json")
    sources = []
    for path in files:
        try:
            data = load_json_no_dup_keys(path)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, DuplicateKeyError) as exc:
            raise SystemExit(f"{path}: cannot read provider file: {exc}") from exc
        if not isinstance(data, dict):
            raise SystemExit(f"{path} must contain a JSON object")
        sources.append(data)
    return sources


def load_id_map() -> dict[str, int]:
    if not ID_MAP_FILE.exists():
        return {}
    try:
        raw = load_json_no_dup_keys(ID_MAP_FILE)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, DuplicateKeyError) as exc:
        raise SystemExit(f"data/id_map.json: cannot read: {exc}") from exc
    if not isinstance(raw, dict):
        raise SystemExit("data/id_map.json must be a JSON object of slug → id")
    out: dict[str, int] = {}
    seen_ids: dict[int, str] = {}
    for slug, pid in raw.items():
        # bool is a subclass of int: True/False must not pass as an id.
        if not isinstance(slug, str) or isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            raise SystemExit(f"data/id_map.json: invalid entry {slug!r}: {pid!r}")
        if pid in seen_ids:
            raise SystemExit(
                f"data/id_map.json: id {pid} assigned to both {seen_ids[pid]!r} and {slug!r}"
            )
        seen_ids[pid] = slug
        out[slug] = pid
    return out


def assign_ids(slugs: list[str], id_map: dict[str, int]) -> dict[str, int]:
    """Return an updated map. Existing assignments are never reused or changed."""
    updated = dict(id_map)
    used = set(updated.values())
    next_id = (max(used) + 1) if used else 1
    new_slugs = sorted(s for s in slugs if s not in updated)
    for slug in new_slugs:
        while next_id in used:
            next_id += 1
        updated[slug] = next_id
        used.add(next_id)
        next_id += 1
    return updated


def provider_record(source: dict, pid: int) -> dict:
    record = {"id": pid}
    for key in PROVIDER_FIELDS:
        if key == "id":
            continue
        if key in source:
            record[key] = source[key]
    return record


def static_models_map(sources: list[dict], id_map: dict[str, int], previous: dict[str, list] | None) -> dict[str, list[str]]:
    """Keep previous key order for existing slugs; append new slugs by id."""
    current: dict[str, list[str]] = {}
    for src in sources:
        # Keep the slug even when the list is empty — 12 current catalogs
        # publish an empty array, and omitting the key would not be lossless.
        if "models" in src:
            current[src["slug"]] = list(src["models"])

    if not previous:
        # Stable: id order
        return {
            slug: current[slug]
            for slug in sorted(current, key=lambda s: id_map[s])
        }

    out: dict[str, list[str]] = {}
    for slug in previous:
        if slug in current:
            out[slug] = current[slug]
    for slug in sorted(current, key=lambda s: id_map[s]):
        if slug not in out:
            out[slug] = current[slug]
    return out


def load_previous_static() -> dict[str, list] | None:
    if not STATIC_OUT.exists():
        return None
    try:
        data = load_json_no_dup_keys(STATIC_OUT)
    except (OSError, json.JSONDecodeError, DuplicateKeyError):
        return None
    if isinstance(data, dict):
        providers = data.get("providers", data)
        if isinstance(providers, dict):
            return providers
    return None


def load_models_catalog() -> dict | None:
    """Existing data/models.json, or None if absent. Corrupt = clean error:
    silently regenerating would throw away live-synced catalogs."""
    if not MODELS_OUT.exists():
        return None
    try:
        data = load_json_no_dup_keys(MODELS_OUT)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, DuplicateKeyError) as exc:
        raise SystemExit(f"data/models.json: cannot read: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("providers"), dict):
        raise SystemExit("data/models.json must be an object with a 'providers' object")
    return data


def ensure_models_catalog(records: list[dict], static: dict[str, list[str]], previous: dict | None) -> dict:
    """models.json must cover exactly the current providers.

    Existing entries (live-synced) are preserved untouched. Providers added
    since the last sync get a static/popular fallback entry immediately, so
    a new provider never waits for the weekly sync to appear; entries for
    removed providers are dropped.
    """
    from datetime import datetime, timezone

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        from sync_models import _models_url_from_base
    except Exception:  # pragma: no cover - endpoint is informational only
        def _models_url_from_base(base):  # type: ignore
            return None

    prev_providers = (previous or {}).get("providers", {})
    now = datetime.now(timezone.utc).isoformat()
    catalog: dict[str, dict] = {}
    for record in records:
        slug = record["slug"]
        existing = prev_providers.get(slug)
        if isinstance(existing, dict) and isinstance(existing.get("models"), list):
            catalog[slug] = existing
            continue
        if slug in static:
            models = list(static[slug])
        else:
            models = list(record.get("popular_models") or [])
        catalog[slug] = {
            "provider_id": record["id"],
            "provider_name": record.get("name", slug),
            "category": record.get("category"),
            "api_base_url": record.get("api_base_url"),
            "models_endpoint": _models_url_from_base(record.get("api_base_url") or ""),
            "count": len(models),
            "source": "static" if models else "unavailable",
            "updated_at": now,
            "models": models,
        }
    changed = previous is None or catalog != prev_providers
    return {
        "updated_at": now if changed else previous.get("updated_at", now),
        "total_providers": len(catalog),
        "total_models": sum(
            e.get("count", len(e.get("models", []))) if isinstance(e, dict) else 0
            for e in catalog.values()
        ),
        "providers": catalog,
    }


def build() -> dict:
    # Import locally so `python scripts/build.py --check` can still run if
    # validate isn't on the path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from validate import validate_sources

    errors = validate_sources()
    if errors:
        print("Provider catalog checks failed:\n", file=sys.stderr)
        for err in errors:
            print(f"  • {err}\n", file=sys.stderr)
        raise SystemExit(1)

    sources = load_sources()
    slugs = [s["slug"] for s in sources]
    id_map = assign_ids(slugs, load_id_map())

    records = [provider_record(src, id_map[src["slug"]]) for src in sources]
    records.sort(key=lambda p: p["id"])

    previous_static = load_previous_static()
    static = static_models_map(sources, id_map, previous_static)

    # id_map written with slugs in id order for easier reading
    ordered_map = {slug: pid for pid, slug in sorted((i, s) for s, i in id_map.items())}

    models_catalog = ensure_models_catalog(records, static, load_models_catalog())

    dump_json(ID_MAP_FILE, ordered_map)
    dump_json(PROVIDERS_OUT, records)
    dump_json(STATIC_OUT, {"providers": static})
    dump_json(MODELS_OUT, models_catalog)

    return {
        "providers": records,
        "static": static,
        "id_map": ordered_map,
        "models": models_catalog,
    }


def semantic_equal_providers(a, b: list) -> list[str]:
    diffs: list[str] = []
    if not isinstance(a, list) or not all(
        isinstance(p, dict) and isinstance(p.get("slug"), str) for p in a
    ):
        return ["data/providers.json is not an array of provider objects with slugs"]
    if len(a) != len(b):
        diffs.append(f"provider count {len(a)} != {len(b)}")
    by_a = {p["slug"]: p for p in a}
    by_b = {p["slug"]: p for p in b}
    if set(by_a) != set(by_b):
        only_a = sorted(set(by_a) - set(by_b))
        only_b = sorted(set(by_b) - set(by_a))
        if only_a:
            diffs.append(f"only in first: {only_a[:10]}")
        if only_b:
            diffs.append(f"only in second: {only_b[:10]}")
    common = set(by_a) & set(by_b)
    for slug in sorted(common, key=lambda s: by_a[s].get("id", 0)):
        if by_a[slug] != by_b[slug]:
            # field-level
            ka, kb = by_a[slug], by_b[slug]
            keys = sorted(set(ka) | set(kb))
            changed = [k for k in keys if ka.get(k) != kb.get(k)]
            diffs.append(f"{slug}: fields differ: {changed}")
    return diffs


def semantic_equal_static(a, b: dict) -> list[str]:
    if not isinstance(a, dict) or not all(isinstance(v, list) for v in a.values()):
        return ["data/static_models.json 'providers' is not an object of slug → model list"]
    diffs: list[str] = []
    if set(a) != set(b):
        only_a = sorted(set(a) - set(b))
        only_b = sorted(set(b) - set(a))
        if only_a:
            diffs.append(f"static only in first: {only_a[:10]}")
        if only_b:
            diffs.append(f"static only in second: {only_b[:10]}")
    for slug in sorted(set(a) & set(b)):
        if list(a[slug]) != list(b[slug]):
            diffs.append(f"{slug}: model list differs ({len(a[slug])} vs {len(b[slug])})")
    return diffs


def _load_artifact(path: Path, diffs: list[str]):
    """Load a published artifact; corrupt/missing becomes a diff, not a crash."""
    if not path.exists():
        diffs.append(f"{path.relative_to(ROOT)} is missing; run python scripts/build.py")
        return None
    try:
        return load_json_no_dup_keys(path)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, DuplicateKeyError) as exc:
        diffs.append(f"{path.relative_to(ROOT)} is unreadable/corrupt: {exc}")
        return None


def check() -> int:
    """Compare would-be output to published artifacts without writing.

    Corrupt artifacts are reported as clean errors (exit 1), never tracebacks.
    Also verifies id_map completeness, models.json coverage, and that
    README.md matches a fresh regeneration (date line normalised).
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from validate import validate_sources

    errors = validate_sources()
    if errors:
        print("Provider catalog checks failed:\n", file=sys.stderr)
        for err in errors:
            print(f"  • {err}\n", file=sys.stderr)
        return 1

    sources = load_sources()
    slugs = [s["slug"] for s in sources]
    slug_set = set(slugs)
    diffs: list[str] = []
    warnings: list[str] = []

    # id_map: every current slug must already have a stable id. Stale slugs
    # (removed providers) are reported as a warning only: ids are never
    # reused, so keeping the assignment is deliberate and build.py cannot
    # "fix" it by dropping the entry.
    try:
        on_disk_map = load_id_map()
    except SystemExit as exc:
        print(f"Generated catalog check failed:\n  • {exc}", file=sys.stderr)
        return 1
    if not ID_MAP_FILE.exists():
        diffs.append("data/id_map.json is missing; run python scripts/build.py")
    missing_ids = sorted(slug_set - set(on_disk_map))
    if missing_ids:
        diffs.append(f"id_map has no id for providers: {missing_ids[:10]}")
    stale_ids = sorted(set(on_disk_map) - slug_set)
    if stale_ids:
        warnings.append(
            f"id_map retains ids for removed providers (never reused): {stale_ids[:10]}"
        )

    id_map = assign_ids(slugs, on_disk_map)
    records = [provider_record(src, id_map[src["slug"]]) for src in sources]
    records.sort(key=lambda p: p["id"])
    static = static_models_map(sources, id_map, load_previous_static())

    current_providers = _load_artifact(PROVIDERS_OUT, diffs)
    if current_providers is not None:
        diffs.extend(semantic_equal_providers(current_providers, records))

    current_static_raw = _load_artifact(STATIC_OUT, diffs)
    if current_static_raw is not None:
        current_static = (
            current_static_raw.get("providers", current_static_raw)
            if isinstance(current_static_raw, dict)
            else current_static_raw
        )
        diffs.extend(semantic_equal_static(current_static, static))

    current_models = _load_artifact(MODELS_OUT, diffs)
    if current_models is not None:
        model_providers = (
            current_models.get("providers") if isinstance(current_models, dict) else None
        )
        if not isinstance(model_providers, dict):
            diffs.append("data/models.json has no 'providers' object")
        else:
            missing_models = sorted(slug_set - set(model_providers))
            stale_models = sorted(set(model_providers) - slug_set)
            if missing_models:
                diffs.append(
                    f"data/models.json is missing providers: {missing_models[:10]}"
                )
            if stale_models:
                diffs.append(
                    f"data/models.json has entries for removed providers: {stale_models[:10]}"
                )

    # README must exist and match regeneration from the would-be catalog
    # (the "Updated <date>." line is normalised so a date-only drift passes).
    if not README_FILE.exists():
        diffs.append("README.md is missing; run python scripts/generate_readme.py")
    else:
        try:
            from generate_readme import compute_model_count, generate_readme

            expected = generate_readme(records, compute_model_count(records, static))
            actual = README_FILE.read_text(encoding="utf-8")
            normalise = lambda text: re.sub(r"Updated \d{4}-\d{2}-\d{2}\.", "Updated <date>.", text)
            if normalise(actual) != normalise(expected):
                diffs.append(
                    "README.md does not match regeneration; "
                    "run python scripts/build.py && python scripts/generate_readme.py"
                )
        except (OSError, UnicodeDecodeError, ValueError, KeyError) as exc:
            diffs.append(f"README.md check could not run: {exc}")

    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)

    if diffs:
        print("Generated catalog is stale or does not match sources:\n", file=sys.stderr)
        for d in diffs:
            print(f"  • {d}", file=sys.stderr)
        print("\nRun: python scripts/build.py && python scripts/generate_readme.py", file=sys.stderr)
        return 1

    print(
        f"OK: {len(records)} providers and {len(static)} static model lists "
        "match the published artifacts."
    )
    return 0

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify published JSON matches sources; do not write",
    )
    args = parser.parse_args()
    if args.check:
        return check()

    result = build()
    print(
        f"Wrote {PROVIDERS_OUT.relative_to(ROOT)} "
        f"({len(result['providers'])} providers), "
        f"{STATIC_OUT.relative_to(ROOT)} "
        f"({len(result['static'])} static lists), "
        f"{MODELS_OUT.relative_to(ROOT)} "
        f"({len(result['models']['providers'])} model catalogs), "
        f"{ID_MAP_FILE.relative_to(ROOT)}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
