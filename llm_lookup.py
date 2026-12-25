#!/usr/bin/env python3
"""
LLM Provider Lookup — search by provider name or API endpoint.

Usage (Python):
    from llm_lookup import lookup, all_providers, get_models, search_models

    lookup("groq")                          # provider details
    get_models("groq")                      # all supported model IDs
    lookup("groq", include_models=True)     # details + models together
    search_models("llama")                  # find model across providers
    all_providers()                         # full list (400+ providers)

Usage (CLI):
    python llm_lookup.py groq
    python llm_lookup.py groq --models
    python llm_lookup.py --search-model llama
    python llm_lookup.py --all
    python scripts/sync_models.py           # refresh live model catalogs
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

# Published artifact assembled by scripts/build.py from data/providers/<slug>.json
_DATA_FILE = Path(__file__).resolve().parent / "data" / "providers.json"
_MODELS_FILE = Path(__file__).resolve().parent / "data" / "models.json"
_PROVIDERS: list[dict[str, Any]] | None = None
_MODELS: dict[str, Any] | None = None


def _load() -> list[dict[str, Any]]:
    """Internal cached catalog. Callers must not mutate the result; public
    functions return deep copies."""
    global _PROVIDERS
    if _PROVIDERS is None:
        with _DATA_FILE.open(encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            raise ValueError("data/providers.json must contain a JSON array")
        _PROVIDERS = [p for p in data if isinstance(p, dict)]
    return _PROVIDERS


def _load_models_db() -> dict[str, Any]:
    global _MODELS
    if _MODELS is None:
        if not _MODELS_FILE.exists():
            _MODELS = {"providers": {}}
        else:
            with _MODELS_FILE.open(encoding="utf-8") as f:
                data = json.load(f)
            _MODELS = data if isinstance(data, dict) else {"providers": {}}
            if not isinstance(_MODELS.get("providers"), dict):
                _MODELS = {"providers": {}}
    return _MODELS


def _slug_for_provider(provider: dict[str, Any]) -> str:
    return provider["slug"]


def get_models(query: str) -> dict[str, Any]:
    """
    Return the full model catalog for a provider.

    Example:
        get_models("groq")
        get_models("api.groq.com")
    """
    result = lookup(query)
    if isinstance(result, list):
        if len(result) != 1:
            raise ValueError(f"Multiple providers matched {query!r}; be more specific.")
        result = result[0]

    slug = result.get("slug")
    db = _load_models_db()
    entry = db.get("providers", {}).get(slug)

    if isinstance(entry, dict) and isinstance(entry.get("models"), list):
        models = [m for m in entry["models"] if isinstance(m, str)]
        return {
            "provider": result.get("name", slug),
            "slug": slug,
            "count": len(models),
            "source": entry.get("source") or "unknown",
            "models_endpoint": entry.get("models_endpoint"),
            "updated_at": entry.get("updated_at"),
            "models": models,
        }

    popular = [m for m in (result.get("popular_models") or []) if isinstance(m, str)]
    return {
        "provider": result.get("name", slug),
        "slug": slug,
        "count": len(popular),
        "source": "popular_models-fallback",
        "models_endpoint": None,
        "updated_at": None,
        "models": popular,
    }

def search_models(text: str) -> list[dict[str, Any]]:
    """Find which providers offer models matching the query string."""
    q = text.strip().lower()
    if not q:
        return []

    hits: list[dict[str, Any]] = []
    db = _load_models_db()
    provider_by_slug = {p["slug"]: p for p in _load()}

    for slug, entry in db.get("providers", {}).items():
        if not isinstance(entry, dict) or not isinstance(entry.get("models"), list):
            continue
        matched = [m for m in entry["models"] if isinstance(m, str) and q in m.lower()]
        if not matched:
            continue
        provider = provider_by_slug.get(slug, {})
        hits.append({
            "provider": entry.get("provider_name") or provider.get("name", slug),
            "slug": slug,
            "category": entry.get("category") or provider.get("category"),
            "api_base_url": entry.get("api_base_url") or provider.get("api_base_url"),
            "match_count": len(matched),
            "models": matched,
        })

    hits.sort(key=lambda x: (-x["match_count"], str(x["provider"])))
    return hits


def lookup_with_models(query: str) -> dict[str, Any] | list[dict[str, Any]]:
    """Provider details merged with full model list.

    Returns a list when the query matches multiple providers (same shape
    contract as lookup), a single dict otherwise.
    """
    provider = lookup(query)
    if isinstance(provider, list):
        return [lookup_with_models(p["slug"]) for p in provider if p.get("slug")]

    models_info = get_models(provider["slug"])
    merged = copy.deepcopy(provider)
    merged["models_count"] = models_info["count"]
    merged["models_source"] = models_info["source"]
    merged["models"] = list(models_info["models"])
    merged["models_endpoint"] = models_info["models_endpoint"]
    return merged

def _normalize(text: str) -> str:
    text = text.strip().lower()
    text = re.sub(r"^https?://", "", text)
    return text.rstrip("/")


def _provider_search_keys(provider: dict[str, Any]) -> set[str]:
    keys: set[str] = set()
    for field in ("name", "slug", "api_base_url"):
        val = provider.get(field)
        if val and isinstance(val, str) and val not in ("Custom endpoint", "Custom webhooks", "Region-dependent", "Self-hosted / enterprise"):
            keys.add(_normalize(val))

    for alias in provider.get("aliases") or []:
        if isinstance(alias, str) and alias.lower() not in {"undefined", "null"}:
            keys.add(_normalize(alias))

    # domain-only key e.g. api.groq.com from full URL
    url = provider.get("api_base_url", "")
    if url.startswith("http"):
        parsed = urlparse(url if "://" in url else f"https://{url}")
        if parsed.netloc:
            keys.add(_normalize(parsed.netloc))

    return keys


def _build_index() -> dict[str, list[dict[str, Any]]]:
    index: dict[str, list[dict[str, Any]]] = {}
    for provider in _load():
        for key in _provider_search_keys(provider):
            index.setdefault(key, []).append(provider)
    return index


_INDEX: dict[str, list[dict[str, Any]]] | None = None


def _get_index() -> dict[str, list[dict[str, Any]]]:
    global _INDEX
    if _INDEX is None:
        _INDEX = _build_index()
    return _INDEX


def lookup(
    query: str | None = None,
    *,
    include_models: bool = False,
) -> dict[str, Any] | list[dict[str, Any]]:
    """
    Look up provider(s) by name, slug, alias, or API endpoint.

    Set include_models=True to attach the full supported model list
    (also for query=None / "all", which returns every provider).

    Returns a single provider dict if one match, a list if multiple,
    or all providers when query is None / empty / "all".
    Returned dicts are deep copies; mutating them does not affect the cache.
    """
    if query is None or not str(query).strip() or str(query).strip().lower() == "all":
        providers = all_providers()
        if include_models:
            return [lookup_with_models(p["slug"]) for p in providers if p.get("slug")]
        return providers
    if include_models:
        return lookup_with_models(str(query))

    q = _normalize(str(query))
    providers = _load()

    def _one_or_many(hits: list[dict[str, Any]]):
        copies = copy.deepcopy(hits)
        return copies[0] if len(copies) == 1 else copies

    slug_hits = [p for p in providers if p.get("slug") == q]
    if slug_hits:
        return _one_or_many(slug_hits)

    name_hits = [p for p in providers if _normalize(str(p.get("name") or "")) == q]
    if name_hits:
        return _one_or_many(name_hits)

    alias_hits = [
        p
        for p in providers
        if q
        in {
            _normalize(a)
            for a in (p.get("aliases") or [])
            if isinstance(a, str) and a.lower() not in {"undefined", "null"}
        }
    ]
    if alias_hits:
        return _one_or_many(alias_hits)

    index = _get_index()
    if q in index:
        return _one_or_many(index[q])

    # partial match on name, slug, aliases, endpoint
    partial: list[dict[str, Any]] = []
    seen: set[int] = set()
    for position, provider in enumerate(providers):
        if position in seen:
            continue
        keys = _provider_search_keys(provider)
        if any(q in k for k in keys):
            partial.append(provider)
            seen.add(position)

    if not partial:
        raise ValueError(f"No provider found for: {query!r}")

    return _one_or_many(partial)

def all_providers(
    category: str | None = None,
    openai_compatible: bool | None = None,
) -> list[dict[str, Any]]:
    """Return all providers (deep copies), optionally filtered."""
    result = list(_load())

    if category:
        cat = category.strip().lower()
        result = [
            p for p in result
            if cat in str(p.get("category") or "").lower()
        ]

    if openai_compatible is not None:
        result = [p for p in result if p.get("openai_compatible") is openai_compatible]

    return copy.deepcopy(result)

def search(text: str) -> list[dict[str, Any]]:
    """Search name, slug, aliases, notes, category, endpoint and model ids.

    Deliberately not a raw-JSON substring match: searching "true" must not
    match every provider whose openai_compatible flag is true.
    """
    q = text.strip().lower()
    if not q:
        return all_providers()

    models_db = _load_models_db().get("providers", {})
    hits: list[dict[str, Any]] = []
    for provider in _load():
        fields: list[str] = []
        for key in ("name", "slug", "notes", "category", "api_base_url", "website", "env_variable"):
            value = provider.get(key)
            if isinstance(value, str):
                fields.append(value)
        for key in ("aliases", "popular_models"):
            value = provider.get(key)
            if isinstance(value, list):
                fields.extend(v for v in value if isinstance(v, str))
        entry = models_db.get(provider.get("slug"))
        if isinstance(entry, dict) and isinstance(entry.get("models"), list):
            fields.extend(m for m in entry["models"] if isinstance(m, str))
        if any(q in field.lower() for field in fields):
            hits.append(provider)
    return copy.deepcopy(hits)

def categories() -> dict[str, int]:
    """Count providers per category."""
    counts: dict[str, int] = {}
    for provider in _load():
        cat = provider.get("category")
        if isinstance(cat, str) and cat:
            counts[cat] = counts.get(cat, 0) + 1
    return counts


def format_provider(provider: dict[str, Any], *, show_all_models: bool = False) -> str:
    """Human-readable single provider summary (defensive about missing keys)."""
    lines = [
        f"#{provider.get('id', '?')} {provider.get('name', provider.get('slug', '?'))} "
        f"[{provider.get('category', '?')}]",
        f"  Website:           {provider.get('website') or 'N/A'}",
        f"  API Base URL:      {provider.get('api_base_url') or 'N/A'}",
        f"  Env Variable:      {provider.get('env_variable') or 'N/A'}",
        f"  OpenAI Compatible: {provider.get('openai_compatible')}",
        f"  Notes:             {provider.get('notes') or ''}",
    ]
    aliases = [a for a in (provider.get("aliases") or []) if isinstance(a, str)]
    if aliases:
        lines.append(f"  Aliases:           {', '.join(aliases)}")

    models = provider.get("models")
    if not isinstance(models, list):
        models = None
    if show_all_models and models is None and provider.get("slug"):
        info = get_models(provider["slug"])
        models = info["models"]
        provider = {**provider, "models_source": info["source"]}

    if show_all_models or models:
        if models:
            source = provider.get("models_source") or "catalog"
            lines.append(f"  Models ({len(models)}, {source}):")
            for model in models:
                lines.append(f"    - {model}")
        else:
            popular = ", ".join(
                m for m in (provider.get("popular_models") or []) if isinstance(m, str)
            )
            lines.append(f"  Popular Models:    {popular}")
    else:
        popular = ", ".join(
            m for m in (provider.get("popular_models") or []) if isinstance(m, str)
        )
        lines.append(f"  Popular Models:    {popular}")

    return "\n".join(lines)

def _print_result(
    result: dict[str, Any] | list[dict[str, Any]],
    as_json: bool,
    *,
    show_all_models: bool = False,
) -> None:
    if as_json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return

    if isinstance(result, list):
        print(f"Found {len(result)} provider(s):\n")
        for i, provider in enumerate(result, 1):
            print(format_provider(provider, show_all_models=show_all_models))
            if i < len(result):
                print()
    else:
        print(format_provider(result, show_all_models=show_all_models))


def _print_model_search(hits: list[dict[str, Any]], as_json: bool) -> None:
    if as_json:
        print(json.dumps(hits, indent=2, ensure_ascii=False))
        return

    if not hits:
        print("No models matched.")
        return

    print(f"Found {len(hits)} provider(s) with matching models:\n")
    for hit in hits:
        print(f"{hit.get('provider')} [{hit.get('category')}] — {hit.get('match_count', 0)} match(es)")
        print(f"  API: {hit.get('api_base_url')}")
        for model in (hit.get("models") or [])[:20]:
            print(f"    - {model}")
        if hit.get("match_count", 0) > 20:
            print(f"    ... and {hit['match_count'] - 20} more")
        print()


def _filter_by_category(result, category: str | None):
    if not category:
        return result
    cat = category.strip().lower()
    if isinstance(result, list):
        return [p for p in result if cat in str(p.get("category") or "").lower()]
    if cat in str(result.get("category") or "").lower():
        return result
    return []


def _attach_models(result):
    if isinstance(result, list):
        return [lookup_with_models(p["slug"]) for p in result if p.get("slug")]
    return lookup_with_models(result["slug"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Look up LLM API providers by name or endpoint URL.",
    )
    parser.add_argument("query", nargs="?", help="Provider name, slug, alias, or API endpoint")
    parser.add_argument("--all", action="store_true", help="List all providers")
    parser.add_argument("--category", "-c", help="Filter by category (Frontier, IaaS, Gateway, Local, ...)")
    parser.add_argument("--search", "-s", help="Search in all fields")
    parser.add_argument("--json", "-j", action="store_true", help="Output as JSON")
    parser.add_argument("--count", action="store_true", help="Show category counts")
    parser.add_argument("--models", "-m", action="store_true", help="Show all supported models")
    parser.add_argument("--search-model", help="Search model IDs across all providers")
    args = parser.parse_args(argv)

    # Never silently ignore a flag combination.
    if args.search_model and (args.models or args.category or args.search or args.all or args.query or args.count):
        parser.error("--search-model cannot be combined with other selectors/flags")
    if args.count and (args.models or args.category or args.search or args.all or args.query):
        parser.error("--count cannot be combined with other selectors/flags")
    if args.search and (args.all or args.query):
        parser.error("--search cannot be combined with a query or --all")

    try:
        if args.count:
            print(json.dumps(categories(), indent=2))
            return 0

        if args.search_model:
            hits = search_models(args.search_model)
            _print_model_search(hits, args.json)
            return 0 if hits else 1

        if args.search:
            result = search(args.search)
            result = _filter_by_category(result, args.category)
            if args.models:
                result = _attach_models(result)
        elif args.all or not args.query:
            result = all_providers(category=args.category)
            if args.models:
                result = _attach_models(result)
        else:
            result = lookup_with_models(args.query) if args.models else lookup(args.query)
            result = _filter_by_category(result, args.category)

        if isinstance(result, list) and not result:
            print("No providers matched.", file=sys.stderr)
            return 1

        _print_result(result, args.json, show_all_models=args.models)
        return 0

    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except BrokenPipeError:
        # e.g. `python llm_lookup.py --all | head`
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except OSError:
            pass
        return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except OSError:
            pass
        raise SystemExit(0)
