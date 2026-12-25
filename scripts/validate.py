#!/usr/bin/env python3
"""Validate per-provider source files and (optionally) PR path rules.

Exit codes:
  0  all checks passed (warnings may still be printed)
  1  validation or path-rule failure (messages printed to stderr)

The validator is meant to run from the *base* branch against the pull
request's data (see .github/workflows/check-pr.yml), so a PR cannot weaken
its own checks. Use --root to point it at another checkout's data tree.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
PROVIDERS_DIR = ROOT / "data" / "providers"
ID_MAP_FILE = ROOT / "data" / "id_map.json"

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
# "all" is reserved: consumers use it as a wildcard / aggregate key.
RESERVED_SLUGS = {"all"}
CATEGORIES = {
    "Frontier",
    "IaaS",
    "Sovereign / Cloud",
    "Gateway",
    "Aggregator",
    "OAuth",
    "Web Cookie",
    "No-auth",
    "Search",
    "Audio",
    "Image / Video",
    "Cloud Agent",
    "Embeddings",
    "Specialized",
    "Local",
}
REQUIRED_FIELDS = (
    "name",
    "slug",
    "category",
    "website",
    "api_base_url",
    "openai_compatible",
    "notes",
)
OPTIONAL_FIELDS = {
    "aliases": list,
    "popular_models": list,
    "env_variable": (str, type(None)),
    "models": list,
}
ALLOWED_FIELDS = set(REQUIRED_FIELDS) | set(OPTIONAL_FIELDS)

# Files contributors must not edit. The build on main regenerates them.
GENERATED_FILES = {
    "README.md",
    "data/providers.json",
    "data/static_models.json",
    "data/models.json",
    "data/id_map.json",
}

# Length caps. Each sits comfortably above the largest value currently in
# data/providers/ (name 39, notes 621, aliases 5, models 893,
# popular_models 10 at the time of writing) while still bounding abuse.
MAX_NAME_LEN = 100
MAX_NOTES_LEN = 1000
MAX_URL_LEN = 500
MAX_ALIAS_LEN = 100
MAX_MODEL_LEN = 200
MAX_ALIASES = 10
MAX_MODELS = 2000
MAX_POPULAR_MODELS = 20

ENV_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")
# Env names that must never be presented as "set this to your API key":
# shell/loader/system variables and CI credentials. Telling a user (or an
# agent following the catalog) to overwrite one of these is dangerous.
ENV_DENYLIST = {
    "PATH",
    "HOME",
    "SHELL",
    "USER",
    "LOGNAME",
    "PWD",
    "OLDPWD",
    "TERM",
    "LANG",
    "LC_ALL",
    "TZ",
    "HOSTNAME",
    "IFS",
    "PS1",
    "ENV",
    "BASH_ENV",
    "ZDOTDIR",
    "NODE_OPTIONS",
    "PYTHONPATH",
    "PYTHONSTARTUP",
    "PYTHONHOME",
    "RUBYOPT",
    "PERL5OPT",
    "JAVA_TOOL_OPTIONS",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "CI",
}
ENV_DENY_PREFIXES = ("LD_", "DYLD_", "GITHUB_", "SUDO_")
# Narrow exceptions: GitHub's own providers legitimately authenticate with
# GITHUB_TOKEN, and those entries already exist in the catalog. The
# denylist still blocks every other provider from claiming it.
ENV_ALLOWLIST_BY_SLUG = {
    "github-copilot": {"GITHUB_TOKEN"},
    "github-models": {"GITHUB_TOKEN"},
}

# api_base_url values that are not URLs. These exact free-text descriptions
# already exist in the catalog (plus the placeholders the README generator
# knows about); anything else must be an http(s) URL. Compared
# case-insensitively after trimming.
API_BASE_URL_FREETEXT = {
    "oauth (provider-specific)",
    "web cookie / browser session",
    "no-auth public endpoint",
    "self-hosted / enterprise",
    "custom pharia deployment",
    "custom endpoint",
    "custom endpoints",
    "custom webhooks",
    "custom cluster endpoints",
    "custom gateway",
    "open alpha",
    "github enterprise host (device-flow oauth)",
    "tracing / observability",
    "evaluation registry",
    "region-dependent",
    "oauth device flow (copilot subscription)",
    "post /v1/chat/completions",
}
# e.g. ${NEON_AI_GATEWAY_BASE_URL}/v1
API_BASE_URL_ENV_RE = re.compile(r"^\$\{[A-Z_][A-Z0-9_]*\}(/[^\s<>\[\]`\"'\\|]*)?$")
# Documented URL placeholders: <resource>, {id}, ${VAR}
PLACEHOLDER_RE = re.compile(r"<[^<>\s]+>|\{[^<>{}\s]+\}|\$\{[^<>{}\s]+\}")


class DuplicateKeyError(ValueError):
    pass


def load_json_no_dup_keys(path: Path):
    def hook(pairs):
        keys = [k for k, _ in pairs]
        dups = [k for k, c in Counter(keys).items() if c > 1]
        if dups:
            raise DuplicateKeyError(f"duplicate keys {dups}")
        return dict(pairs)

    with path.open(encoding="utf-8") as f:
        return json.load(f, object_pairs_hook=hook)


def provider_files() -> list[Path]:
    if not PROVIDERS_DIR.is_dir():
        return []
    return sorted(PROVIDERS_DIR.glob("*.json"))


def _rel(path: Path) -> str:
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _has_control_or_bidi(value: str) -> bool:
    """Control (Cc), format/bidi-override (Cf) and surrogate chars."""
    return any(unicodedata.category(ch) in ("Cc", "Cf", "Cs") for ch in value)


def _normalize_name(value: str) -> str:
    """Unicode-aware comparison key: casefolded alphanumerics only.

    Keeps non-ASCII letters, so e.g. "ai&" and a Chinese name ending in
    "AI" do not collide just because ASCII stripping would reduce both
    to "ai".
    """
    return "".join(ch for ch in value.casefold() if ch.isalnum())


def _ok_list_of_strings(value, field: str, slug: str) -> str | None:
    if not isinstance(value, list):
        return f"{slug}: `{field}` must be a list of strings"
    bad = [x for x in value if not isinstance(x, str) or not x.strip()]
    if bad:
        return f"{slug}: `{field}` must contain only non-empty strings"
    return None


def _check_url(value: str, *, allow_placeholders: bool) -> str | None:
    """Return an error message if value is not a safe http(s) URL."""
    if len(value) > MAX_URL_LEN:
        return f"must be at most {MAX_URL_LEN} characters"
    if value != value.strip() or any(ch.isspace() for ch in value):
        return "must not contain whitespace"
    if _has_control_or_bidi(value):
        return "must not contain control or bidi-override characters"
    # Markdown / HTML break-out characters. Parentheses are allowed in an
    # api_base_url only as part of nothing at all: real URLs here do not
    # use them, and ")"/"](" would break the generated README link.
    forbidden = set("()[]<>`\"'\\|")
    if allow_placeholders:
        # <resource> / {id} / ${VAR} are documented placeholders; validate
        # the URL with them substituted, but reject stray angle brackets
        # or braces that are not part of a placeholder.
        stripped = PLACEHOLDER_RE.sub("placeholder", value)
        if any(ch in stripped for ch in "<>{}"):
            return "contains a malformed placeholder (use <name>, {name} or ${NAME})"
        check_value = stripped
    else:
        if any(ch in value for ch in "<>{}$"):
            return "must be a plain URL without placeholders"
        check_value = value
    # Allow an IPv6 literal host (http://[::1]:11434/v1) and a placeholder
    # port (http://localhost:${PORT}/v1) without weakening the checks below.
    check_value = re.sub(r"://\[[0-9a-fA-F:]+\]", "://localhost", check_value)
    check_value = re.sub(r":placeholder(?=/|$)", ":8080", check_value)
    if any(ch in check_value for ch in forbidden):
        return "must not contain markdown or quote characters (()[]<>`\"'\\|)"
    if "](" in value or ")(" in value:
        return "must not contain markdown link syntax"

    try:
        parsed = urlparse(check_value)
        # Accessing .port raises ValueError on a malformed port.
        _ = parsed.port
    except ValueError:
        return "is not a well-formed URL"
    if parsed.scheme not in ("http", "https"):
        return "must start with http:// or https://"
    if parsed.username or parsed.password:
        return "must not embed credentials (user:pass@host)"
    host = parsed.hostname
    if not host:
        return "must include a host"
    if host != "localhost" and "." not in host and "placeholder" not in host:
        return "host must be a domain name or localhost"
    return None


def _validate_website(rel: str, value) -> list[str]:
    if not isinstance(value, str):
        return [f"{rel}: `website` must be a string"]
    if not value.strip():
        return [f"{rel}: `website` must be a non-empty http(s) URL"]
    err = _check_url(value, allow_placeholders=False)
    if err:
        return [f"{rel}: `website` {err}: {value!r}"]
    return []


def _validate_api_base_url(rel: str, value) -> list[str]:
    if not isinstance(value, str):
        return [f"{rel}: `api_base_url` must be a string"]
    if not value.strip():
        return [f"{rel}: `api_base_url` must be a non-empty string"]
    if len(value) > MAX_URL_LEN:
        return [f"{rel}: `api_base_url` must be at most {MAX_URL_LEN} characters"]
    if _has_control_or_bidi(value):
        return [f"{rel}: `api_base_url` must not contain control or bidi-override characters"]
    if value.strip().casefold() in API_BASE_URL_FREETEXT:
        return []
    if API_BASE_URL_ENV_RE.match(value):
        return []
    err = _check_url(value, allow_placeholders=True)
    if err:
        return [
            f"{rel}: `api_base_url` {err}: {value!r}. Use an http(s) URL "
            "(placeholders like <resource>, {id} or ${VAR} are allowed) or "
            "one of the documented free-text values such as "
            "'Web cookie / browser session' or 'OAuth (provider-specific)'."
        ]
    return []


def _validate_string_list(rel: str, data: dict, field: str, max_items: int,
                          max_len: int, allow_placeholders: bool = False) -> list[str]:
    if field not in data:
        return []
    err = _ok_list_of_strings(data[field], field, rel)
    if err:
        return [err]
    errors: list[str] = []
    items = data[field]
    if len(items) > max_items:
        errors.append(f"{rel}: `{field}` has {len(items)} entries; at most {max_items} allowed")
    for item in items:
        if len(item) > max_len:
            errors.append(f"{rel}: `{field}` entry {item[:40]!r}… exceeds {max_len} characters")
        if _has_control_or_bidi(item):
            errors.append(f"{rel}: `{field}` entry {item!r} contains control or bidi-override characters")
        # Model ids may carry documented placeholders, e.g.
        # gpt://<folder_ID>/yandexgpt/latest; aliases may not.
        checked = PLACEHOLDER_RE.sub("placeholder", item) if allow_placeholders else item
        if any(ch in checked for ch in "[]<>`|") or "](" in item:
            errors.append(f"{rel}: `{field}` entry {item!r} contains markdown characters")
    # Duplicate entries (case-insensitive, trimmed).
    seen: dict[str, str] = {}
    for item in items:
        key = item.strip().casefold()
        if key in seen:
            errors.append(
                f"{rel}: `{field}` contains duplicate entry {item!r} "
                f"(already listed as {seen[key]!r})"
            )
        else:
            seen[key] = item
    return errors


def validate_provider(path: Path, data: dict) -> list[str]:
    errors: list[str] = []
    rel = _rel(path)
    stem = path.stem

    if not isinstance(data, dict):
        return [f"{rel}: file must contain a JSON object"]

    if "id" in data:
        errors.append(
            f"{rel}: do not include an `id` field. IDs are assigned automatically "
            "when your PR is merged. Remove `id` and keep `slug` as the identifier."
        )

    unknown = set(data) - ALLOWED_FIELDS - {"id"}
    if unknown:
        errors.append(
            f"{rel}: unknown fields {sorted(unknown)}. Allowed fields: "
            + ", ".join(sorted(ALLOWED_FIELDS))
        )

    for field in REQUIRED_FIELDS:
        if field not in data:
            errors.append(f"{rel}: missing required field `{field}`")

    slug = data.get("slug")
    if isinstance(slug, str):
        if not SLUG_RE.match(slug):
            errors.append(
                f"{rel}: slug {slug!r} must be lowercase letters, digits, "
                "dots, underscores, or hyphens, and start with a letter or digit."
            )
        if slug in RESERVED_SLUGS:
            errors.append(f"{rel}: slug {slug!r} is reserved and cannot be used")
        if slug != stem:
            errors.append(
                f"{rel}: filename must be `data/providers/{slug}.json` "
                f"(it is `{path.name}`). Rename the file to match the slug."
            )
    elif "slug" in data:
        errors.append(f"{rel}: `slug` must be a string")

    if "name" in data:
        name = data["name"]
        if not (isinstance(name, str) and name.strip()):
            errors.append(f"{rel}: `name` must be a non-empty string")
        else:
            if len(name) > MAX_NAME_LEN:
                errors.append(f"{rel}: `name` must be at most {MAX_NAME_LEN} characters")
            if _has_control_or_bidi(name):
                errors.append(f"{rel}: `name` must not contain control or bidi-override characters")
            # Parentheses are fine (many names use them); link/HTML syntax is not.
            if any(ch in name for ch in "[]<>`|") or "](" in name:
                errors.append(f"{rel}: `name` must not contain markdown or HTML characters ([]<>`|)")
            if not _normalize_name(name):
                errors.append(f"{rel}: `name` must contain at least one letter or digit")

    if "category" in data:
        category = data["category"]
        if not isinstance(category, str) or category not in CATEGORIES:
            errors.append(
                f"{rel}: category {category!r} is not valid. "
                f"Use one of: {', '.join(sorted(CATEGORIES))}"
            )

    if "website" in data:
        errors.extend(_validate_website(rel, data["website"]))
    if "api_base_url" in data:
        errors.extend(_validate_api_base_url(rel, data["api_base_url"]))

    if "notes" in data:
        notes = data["notes"]
        if not isinstance(notes, str):
            errors.append(f"{rel}: `notes` must be a string")
        else:
            if len(notes) > MAX_NOTES_LEN:
                errors.append(f"{rel}: `notes` must be at most {MAX_NOTES_LEN} characters")
            if _has_control_or_bidi(notes):
                errors.append(f"{rel}: `notes` must not contain control or bidi-override characters")

    if "openai_compatible" in data and not isinstance(data["openai_compatible"], bool):
        errors.append(f"{rel}: `openai_compatible` must be true or false")

    if "env_variable" in data:
        env = data["env_variable"]
        if env is not None:
            if not isinstance(env, str):
                errors.append(f"{rel}: `env_variable` must be a string or null")
            elif not ENV_RE.match(env) or len(env) > 100:
                errors.append(
                    f"{rel}: `env_variable` {env!r} must match ^[A-Z_][A-Z0-9_]*$ "
                    "(uppercase letters, digits and underscores)"
                )
            elif (env in ENV_DENYLIST or env.startswith(ENV_DENY_PREFIXES)) and env not in ENV_ALLOWLIST_BY_SLUG.get(slug if isinstance(slug, str) else "", set()):
                errors.append(
                    f"{rel}: `env_variable` {env!r} is a system/CI variable name "
                    "and cannot be used for a provider API key"
                )

    errors.extend(_validate_string_list(rel, data, "aliases", MAX_ALIASES, MAX_ALIAS_LEN))
    errors.extend(_validate_string_list(rel, data, "popular_models", MAX_POPULAR_MODELS, MAX_MODEL_LEN, allow_placeholders=True))
    errors.extend(_validate_string_list(rel, data, "models", MAX_MODELS, MAX_MODEL_LEN, allow_placeholders=True))

    return errors


def validate_sources_with_warnings() -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []

    if not PROVIDERS_DIR.is_dir():
        return ["No provider files found under data/providers/*.json"], warnings

    # Nothing but regular <slug>.json files belongs in data/providers/.
    for entry in sorted(PROVIDERS_DIR.iterdir()):
        if entry.is_symlink():
            errors.append(f"{_rel(entry)}: symlinks are not allowed in data/providers/")
        elif entry.is_dir():
            errors.append(f"{_rel(entry)}: subdirectories are not allowed in data/providers/")
        elif entry.suffix != ".json":
            errors.append(
                f"{_rel(entry)}: only <slug>.json provider files belong in data/providers/"
            )

    files = [p for p in provider_files() if not p.is_symlink()]
    if not files:
        errors.append("No provider files found under data/providers/*.json")
        return errors, warnings

    providers: list[tuple[Path, dict]] = []
    for path in files:
        try:
            data = load_json_no_dup_keys(path)
        except DuplicateKeyError as exc:
            errors.append(f"{_rel(path)}: {exc}")
            continue
        except json.JSONDecodeError as exc:
            errors.append(
                f"{_rel(path)}: invalid JSON ({exc.msg} at line {exc.lineno})"
            )
            continue
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f"{_rel(path)}: could not be read as UTF-8 JSON ({exc})")
            continue

        errors.extend(validate_provider(path, data))
        if isinstance(data, dict):
            providers.append((path, data))

    slugs = [d["slug"] for _, d in providers if isinstance(d.get("slug"), str)]
    slug_set = set(slugs)
    for slug, n in sorted(Counter(slugs).items()):
        if n > 1:
            errors.append(f"slug `{slug}` appears in {n} files; slugs must be unique")

    # Duplicate provider names (normalized) would make lookup ambiguous.
    name_owners: dict[str, tuple[str, str]] = {}
    for path, data in providers:
        name = data.get("name")
        slug = data.get("slug") if isinstance(data.get("slug"), str) else _rel(path)
        if not isinstance(name, str) or not name.strip():
            continue
        key = _normalize_name(name)
        if not key:
            continue
        if key in name_owners and name_owners[key][0] != slug:
            errors.append(
                f"{_rel(path)}: name {name!r} duplicates the name of "
                f"`{name_owners[key][0]}` ({name_owners[key][1]!r}); "
                "provider names must be unique"
            )
        else:
            name_owners.setdefault(key, (slug, name))

    # Aliases: unique across providers, and must not shadow another
    # provider's slug or name. An alias equal to its own slug/name is
    # redundant but harmless and already exists in the catalog.
    alias_owners: dict[str, str] = {}
    for path, data in providers:
        slug = data.get("slug") if isinstance(data.get("slug"), str) else _rel(path)
        aliases = data.get("aliases")
        if not isinstance(aliases, list):
            continue
        for alias in aliases:
            if not isinstance(alias, str):
                continue
            key = alias.strip().casefold()
            if not key:
                continue
            if key in alias_owners and alias_owners[key] != slug:
                errors.append(
                    f"{_rel(path)}: alias {alias!r} is already used by "
                    f"`{alias_owners[key]}`"
                )
            else:
                alias_owners.setdefault(key, slug)
            if key in slug_set and key != slug:
                errors.append(
                    f"{_rel(path)}: alias {alias!r} is the slug of another "
                    "provider and would shadow it in lookups"
                )
            norm = _normalize_name(alias)
            if norm and norm in name_owners and name_owners[norm][0] != slug:
                errors.append(
                    f"{_rel(path)}: alias {alias!r} matches the name of "
                    f"provider `{name_owners[norm][0]}` "
                    f"({name_owners[norm][1]!r}) and would shadow it in lookups"
                )

    # --- warnings (do not fail validation) ---
    site_owners: dict[tuple[str, str], str] = {}
    for path, data in providers:
        slug = data.get("slug") if isinstance(data.get("slug"), str) else _rel(path)
        models = data.get("models") if isinstance(data.get("models"), list) else []
        popular = (
            data.get("popular_models")
            if isinstance(data.get("popular_models"), list)
            else []
        )
        if not models and not popular:
            warnings.append(
                f"{_rel(path)}: provider has no `models` and no "
                "`popular_models`; add at least one known model id"
            )
        elif models and popular:
            model_keys = {
                m.strip().casefold() for m in models if isinstance(m, str)
            }
            missing = [
                m for m in popular
                if isinstance(m, str) and m.strip().casefold() not in model_keys
            ]
            if missing:
                warnings.append(
                    f"{_rel(path)}: `popular_models` not present in `models`: "
                    + ", ".join(repr(m) for m in missing)
                )
        website = data.get("website")
        api = data.get("api_base_url")
        if isinstance(website, str) and isinstance(api, str):
            pair = (website.strip().casefold(), api.strip().casefold())
            if pair in site_owners and site_owners[pair] != slug:
                warnings.append(
                    f"{_rel(path)}: same website + api_base_url as "
                    f"`{site_owners[pair]}`; check this is not a duplicate provider"
                )
            else:
                site_owners.setdefault(pair, slug)

    if ID_MAP_FILE.is_symlink():
        errors.append("data/id_map.json: symlinks are not allowed")
    elif ID_MAP_FILE.exists():
        try:
            id_map = load_json_no_dup_keys(ID_MAP_FILE)
        except DuplicateKeyError as exc:
            errors.append(f"data/id_map.json: {exc}")
        except json.JSONDecodeError as exc:
            errors.append(f"data/id_map.json: invalid JSON ({exc})")
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f"data/id_map.json: could not be read as UTF-8 JSON ({exc})")
        else:
            if not isinstance(id_map, dict):
                errors.append("data/id_map.json: must be a JSON object of slug → id")
            else:
                ids = []
                for slug, pid in id_map.items():
                    # bool is a subclass of int: True/False are not ids.
                    if (
                        not isinstance(slug, str)
                        or isinstance(pid, bool)
                        or not isinstance(pid, int)
                        or pid <= 0
                    ):
                        errors.append(
                            "data/id_map.json: entries must be string slugs and "
                            f"positive integer ids (got {slug!r}: {pid!r})"
                        )
                        continue
                    ids.append(pid)
                for pid, n in sorted(Counter(ids).items()):
                    if n > 1:
                        owners = [s for s, i in id_map.items() if i == pid]
                        errors.append(
                            f"data/id_map.json: id {pid} is assigned to more than one slug: {owners}"
                        )

    return errors, warnings


def validate_sources() -> list[str]:
    """Errors only; kept for scripts/build.py which imports this."""
    errors, _warnings = validate_sources_with_warnings()
    return errors


def _changed_entries(base: str) -> list[tuple[str, str, list[str]]]:
    """(status, new_mode, paths) for base...HEAD, renames included.

    Uses --raw -z so filenames with spaces/newlines cannot smuggle a path
    past the checks, and both sides of a rename/copy are reported.
    """
    subprocess.check_call(
        ["git", "rev-parse", "--verify", base],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    raw = subprocess.check_output(
        ["git", "diff", "--raw", "-z", "-M", f"{base}...HEAD"],
        cwd=ROOT,
    )
    tokens = raw.decode("utf-8", "surrogateescape").split("\0")
    entries: list[tuple[str, str, list[str]]] = []
    i = 0
    while i < len(tokens):
        header = tokens[i]
        i += 1
        if not header:
            continue
        if not header.startswith(":"):
            raise ValueError(f"unexpected git diff --raw output: {header!r}")
        fields = header[1:].split()
        # :<old-mode> <new-mode> <old-sha> <new-sha> <status>[score]
        new_mode = fields[1] if len(fields) > 1 else ""
        status = fields[4] if len(fields) > 4 else ""
        n_paths = 2 if status[:1] in ("R", "C") else 1
        paths = tokens[i:i + n_paths]
        i += n_paths
        entries.append((status, new_mode, paths))
    return entries


def validate_pr_paths(base: str) -> list[str]:
    """Fail if the PR edits generated artifacts. Keep the message actionable."""
    errors: list[str] = []
    try:
        entries = _changed_entries(base)
    except (subprocess.CalledProcessError, ValueError):
        return [
            f"Could not diff against {base!r}. In CI, check out the PR with fetch-depth: 0."
        ]

    if not entries:
        return []

    # Only treat id_map as generated once it already exists on the base branch,
    # so the first migration PR can add it.
    generated = set(GENERATED_FILES)
    base_has_id_map = (
        subprocess.call(
            ["git", "cat-file", "-e", f"{base}:data/id_map.json"],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        == 0
    )
    if not base_has_id_map:
        generated.discard("data/id_map.json")

    # Both sides of a rename/copy count: renaming README.md away (or a
    # provider file onto a generated path) is still editing it.
    touched_generated = sorted({
        p for _status, _mode, paths in entries for p in paths if p in generated
    })
    if touched_generated:
        listed = ", ".join(f"`{p}`" for p in touched_generated)
        errors.append(
            "Please don't edit generated files in a pull request: "
            + listed
            + ".\n\n"
            "To add or update a provider, create or edit only "
            "`data/providers/<slug>.json` (include a `models` list for known model IDs). "
            "Do not set an `id`, and do not edit README.md, data/providers.json, "
            "data/static_models.json, or data/models.json.\n\n"
            "After your PR is merged, a GitHub Action assigns a stable id, "
            "rebuilds the combined JSON files, and regenerates the README."
        )

    # Provider entries must be plain data files: no symlinks (120000),
    # gitlinks/submodules (160000) or executables (100755).
    for _status, new_mode, paths in entries:
        for p in paths:
            if p.startswith("data/providers/") and new_mode in (
                "120000",
                "160000",
                "100755",
            ):
                errors.append(
                    f"`{p}` has git mode {new_mode}; provider files must be "
                    "regular non-executable files (no symlinks or submodules)."
                )

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--diff-base",
        help="Git ref to diff against for PR path checks (e.g. the pull request base SHA)",
    )
    parser.add_argument(
        "--root",
        help="Repository root whose data/ tree to validate "
        "(default: the checkout containing this script). CI passes the PR "
        "checkout here while running this script from the base branch.",
    )
    args = parser.parse_args()

    if args.root:
        global ROOT, PROVIDERS_DIR, ID_MAP_FILE
        ROOT = Path(args.root).resolve()
        PROVIDERS_DIR = ROOT / "data" / "providers"
        ID_MAP_FILE = ROOT / "data" / "id_map.json"

    errors, warnings = validate_sources_with_warnings()
    if args.diff_base:
        errors.extend(validate_pr_paths(args.diff_base))

    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)
    if warnings:
        print(f"{len(warnings)} warning(s); warnings do not fail validation.",
              file=sys.stderr)

    if errors:
        print("Provider catalog checks failed:\n", file=sys.stderr)
        for err in errors:
            print(f"  • {err}\n", file=sys.stderr)
        print(
            "See docs/contributing.md for the file format and an example.",
            file=sys.stderr,
        )
        return 1

    n = len([p for p in provider_files() if not p.is_symlink()])
    print(f"OK: {n} provider files passed validation.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
