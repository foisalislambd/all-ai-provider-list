#!/usr/bin/env python3
"""
Sync model catalogs into data/models.json.

Public APIs (no key): OpenRouter, DeepInfra, HuggingFace, ...
Optional live fetch via env API keys: OPENAI_API_KEY, GROQ_API_KEY, etc.

Safety properties:
  - Authorization is stripped when a redirect crosses to another host.
  - Responses are size-capped; model ids are count/length/charset-capped.
  - One bad endpoint never crashes the sync, and a failed or implausibly
    shrunken fetch keeps the previous catalog entry instead of wiping it.
  - Every provider in data/providers.json gets an entry (static/popular
    fallback when no live fetch is available), and only those providers.

Run:  python scripts/sync_models.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROVIDERS_FILE = ROOT / "data" / "providers.json"
STATIC_FILE = ROOT / "data" / "static_models.json"
OUTPUT_FILE = ROOT / "data" / "models.json"

MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_MODELS_PER_PROVIDER = 5000
MAX_MODEL_ID_LENGTH = 200
# A live result smaller than half the previous catalog (when the previous
# catalog was non-trivial) is treated as a broken endpoint, not truth.
SHRINK_GUARD_MIN_PREVIOUS = 10

# slug -> public GET /v1/models URL (no auth)
PUBLIC_MODEL_APIS: dict[str, str] = {
    "openrouter": "https://openrouter.ai/api/v1/models",
    "deepinfra": "https://api.deepinfra.com/v1/openai/models",
    "huggingface": "https://router.huggingface.co/v1/models",
    "vultr": "https://api.vultrinference.com/v1/models",
    "berget": "https://api.berget.ai/v1/models",
    "lilac": "https://api.getlilac.com/v1/models",
    "abacus": "https://routellm.abacus.ai/v1/models",
    "near-ai": "https://cloud-api.near.ai/v1/models",
    "llmtr": "https://llmtr.com/v1/models",
    "aihubmix": "https://aihubmix.com/v1/models",
    "empiriolabs": "https://api.empiriolabs.ai/v1/models",
    "aiand": "https://api.aiand.com/v1/models",
    "ambient": "https://api.ambient.xyz/v1/models",
    "tinfoil": "https://inference.tinfoil.sh/v1/models",
    "iteracompute": "https://api.iteracompute.com/v1/models",
    "routing-run": "https://api.routing.run/v1/models",
    "salad": "https://ai.salad.cloud/v1/models",
    "infercom": "https://api.infercom.ai/v1/models",
    "cloudrift": "https://inference.cloudrift.ai/v1/models",
    "martian": "https://api.withmartian.com/v1/models",
    "cometapi": "https://api.cometapi.com/api/models",
    # Not /v1/models - SAGG's public model listing lives at /models (no
    # /v1/ prefix on this specific route), so the generic
    # _models_url_from_base() derivation from api_base_url below would
    # guess wrong for this one entry; verified live against the real
    # endpoint before adding.
    "sagg": "https://api.privatedeskai.com/models",
}

# slug -> (env_var, models_url)
AUTH_MODEL_APIS: dict[str, tuple[str, str]] = {
    "openai": ("OPENAI_API_KEY", "https://api.openai.com/v1/models"),
    "groq": ("GROQ_API_KEY", "https://api.groq.com/openai/v1/models"),
    "together": ("TOGETHER_API_KEY", "https://api.together.xyz/v1/models"),
    "fireworks": ("FIREWORKS_API_KEY", "https://api.fireworks.ai/inference/v1/models"),
    "mistral": ("MISTRAL_API_KEY", "https://api.mistral.ai/v1/models"),
    "deepseek": ("DEEPSEEK_API_KEY", "https://api.deepseek.com/v1/models"),
    "xai": ("XAI_API_KEY", "https://api.x.ai/v1/models"),
    "cerebras": ("CEREBRAS_API_KEY", "https://api.cerebras.ai/v1/models"),
    "sambanova": ("SAMBANOVA_API_KEY", "https://api.sambanova.ai/v1/models"),
    "nebius": ("NEBIUS_API_KEY", "https://api.studio.nebius.ai/v1/models"),
    "sakana-fugu": ("SAKANA_API_KEY", "https://api.sakana.ai/v1/models"),
}


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but never forward Authorization to another host."""

    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlparse(newurl)
        if parsed.scheme.lower() not in ("http", "https"):
            raise urllib.error.URLError(f"refusing redirect to {parsed.scheme!r} URL")
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            old_host = urllib.parse.urlparse(req.full_url).netloc.lower()
            if parsed.netloc.lower() != old_host:
                new_req.remove_header("Authorization")
        return new_req


def _http_get_json(url: str, api_key: str | None = None, timeout: int = 30) -> dict | list:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"refusing to fetch non-http(s) URL: {url!r}")
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, headers=headers)
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError(f"response from {parsed.netloc} exceeds {MAX_RESPONSE_BYTES} bytes")
    return json.loads(raw.decode("utf-8"))


def _valid_model_id(value) -> str | None:
    """A model id must be a string with no whitespace/control characters."""
    if not isinstance(value, str):
        return None
    if not value or len(value) > MAX_MODEL_ID_LENGTH:
        return None
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return None
    return value


def _extract_model_ids(payload) -> list[str]:
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        items = payload.get("data")
        if not isinstance(items, list):
            items = payload.get("models")
        if not isinstance(items, list):
            return []
    else:
        return []
    ids: set[str] = set()
    for item in items:
        candidate = None
        if isinstance(item, str):
            candidate = item
        elif isinstance(item, dict):
            for key in ("id", "name", "model"):
                if isinstance(item.get(key), str):
                    candidate = item[key]
                    break
        valid = _valid_model_id(candidate)
        if valid is not None:
            ids.add(valid)
    return sorted(ids)[:MAX_MODELS_PER_PROVIDER]


def _models_url_from_base(base: str) -> str | None:
    if not base or not isinstance(base, str):
        return None
    parsed = urllib.parse.urlparse(base.strip())
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    path = parsed.path.rstrip("/")
    if path.endswith("/chat/completions"):
        path = path[: -len("/chat/completions")] + "/models"
    elif path.endswith("/models"):
        pass
    elif path.endswith("/v1") or "/v1/" in path:
        path = path + "/models"
    else:
        path = path + "/v1/models"
    # Query and fragment never carry over to the models endpoint.
    return urllib.parse.urlunparse((parsed.scheme.lower(), parsed.netloc, path, "", "", ""))


def load_providers() -> list[dict]:
    with PROVIDERS_FILE.open(encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError("data/providers.json must be an array")
    return [p for p in data if isinstance(p, dict) and isinstance(p.get("slug"), str)]


def load_static() -> dict[str, list[str]]:
    if not STATIC_FILE.exists():
        return {}
    with STATIC_FILE.open(encoding="utf-8") as f:
        data = json.load(f)
    providers = data.get("providers", data) if isinstance(data, dict) else {}
    return providers if isinstance(providers, dict) else {}


def load_previous() -> dict:
    """Previous models.json ({} if absent/corrupt) for failure preservation."""
    if not OUTPUT_FILE.exists():
        return {}
    try:
        with OUTPUT_FILE.open(encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(f"warning: previous models.json unreadable ({exc}); starting fresh", file=sys.stderr)
        return {}
    return data if isinstance(data, dict) else {}


def fetch_live(slug: str) -> tuple[list[str], str]:
    """Return (model ids, status). Status suffix '-failed' means an endpoint
    was tried and errored, as opposed to not configured / no key."""
    if slug in PUBLIC_MODEL_APIS:
        try:
            payload = _http_get_json(PUBLIC_MODEL_APIS[slug])
            return _extract_model_ids(payload), "live-public"
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            # ValueError covers JSONDecodeError, UnicodeDecodeError, size cap.
            return [], f"live-public-failed: {exc}"

    if slug in AUTH_MODEL_APIS:
        env_var, url = AUTH_MODEL_APIS[slug]
        key = os.environ.get(env_var)
        if not key:
            return [], "skipped-no-api-key"
        try:
            payload = _http_get_json(url, api_key=key)
            return _extract_model_ids(payload), "live-auth"
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            return [], f"live-auth-failed: {exc}"

    return [], "not-configured"


def _previous_models(previous: dict, slug: str) -> list[str]:
    entry = (previous.get("providers") or {}).get(slug)
    if isinstance(entry, dict) and isinstance(entry.get("models"), list):
        return [m for m in entry["models"] if isinstance(m, str)]
    return []


def sync() -> dict:
    providers = load_providers()
    static = load_static()
    previous = load_previous()
    previous_providers = previous.get("providers") or {}
    catalog: dict[str, dict] = {}
    now = datetime.now(timezone.utc).isoformat()

    for provider in providers:
        slug = provider["slug"]
        prev_entry = previous_providers.get(slug) if isinstance(previous_providers, dict) else None
        prev_models = _previous_models(previous, slug)
        live_ids, live_status = fetch_live(slug)
        # An intentionally empty static list is authoritative; the popular
        # fallback applies only when there is no static list at all.
        if slug in static:
            static_ids = static[slug] if isinstance(static[slug], list) else []
        else:
            static_ids = provider.get("popular_models") or []
        static_ids = [m for m in static_ids if isinstance(m, str)]

        if live_ids:
            models = live_ids
            source = live_status
            if (
                len(prev_models) >= SHRINK_GUARD_MIN_PREVIOUS
                and len(models) * 2 < len(prev_models)
            ):
                print(
                    f"warning: {slug}: live catalog shrank {len(prev_models)} -> "
                    f"{len(models)} (>50%); keeping previous entry",
                    file=sys.stderr,
                )
                models = prev_models
                source = (prev_entry or {}).get("source") or "previous"
        elif "-failed" in live_status and prev_models:
            print(
                f"warning: {slug}: {live_status}; keeping previous "
                f"{len(prev_models)} models",
                file=sys.stderr,
            )
            models = prev_models
            source = (prev_entry or {}).get("source") or "previous"
        elif (
            prev_models
            and str((prev_entry or {}).get("source", "")).startswith("live")
            and len(prev_models) >= SHRINK_GUARD_MIN_PREVIOUS
            and len(static_ids) * 2 < len(prev_models)
        ):
            # Live fetch unavailable this run (e.g. key removed): do not
            # silently replace a large live catalog with a small static list.
            print(
                f"warning: {slug}: live fetch unavailable ({live_status}) and "
                f"static fallback would shrink {len(prev_models)} -> "
                f"{len(static_ids)}; keeping previous entry",
                file=sys.stderr,
            )
            models = prev_models
            source = (prev_entry or {}).get("source") or "previous"
        else:
            models = static_ids
            source = "static" if models else "unavailable"

        # updated_at moves only when this provider's model list changes.
        if prev_entry is not None and prev_models == models and prev_entry.get("updated_at"):
            updated_at = prev_entry["updated_at"]
        else:
            updated_at = now

        catalog[slug] = {
            "provider_id": provider.get("id"),
            "provider_name": provider.get("name", slug),
            "category": provider.get("category"),
            "api_base_url": provider.get("api_base_url"),
            "models_endpoint": _models_url_from_base(provider.get("api_base_url") or ""),
            "count": len(models),
            "source": source,
            "updated_at": updated_at,
            "models": models,
        }

    changed = catalog != previous_providers
    output = {
        "updated_at": now if changed else previous.get("updated_at", now),
        "total_providers": len(catalog),
        "total_models": sum(v["count"] for v in catalog.values()),
        "providers": catalog,
    }

    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(output, indent=2, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        dir=str(OUTPUT_FILE.parent), prefix=OUTPUT_FILE.name + ".", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, OUTPUT_FILE)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    return output


def main() -> None:
    result = sync()
    live = sum(1 for p in result["providers"].values() if str(p["source"]).startswith("live"))
    print(f"Synced {result['total_providers']} providers, {result['total_models']} total model IDs")
    print(f"  Live catalogs: {live}")
    print(f"  Written to: {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
