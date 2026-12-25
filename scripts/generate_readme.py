#!/usr/bin/env python3
"""Rebuild README.md from data/providers.json."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

ROOT = Path(__file__).resolve().parent.parent
PROVIDERS_FILE = ROOT / "data" / "providers.json"
STATIC_FILE = ROOT / "data" / "static_models.json"
README_FILE = ROOT / "README.md"
MCP_SECTION_FILE = ROOT / "scripts" / "templates" / "mcp_section.md"
STAR_HISTORY_FILE = ROOT / "scripts" / "templates" / "star_history.md"
_FALLBACK_MCP_TOOL_COUNT = 13


def mcp_tool_count() -> int:
    """Derive the MCP tool count from mcp/src/server.ts registerTool calls,
    so the README cannot drift from the server. Falls back to the last known
    count if the source file is not present."""
    server = ROOT / "mcp" / "src" / "server.ts"
    try:
        text = server.read_text(encoding="utf-8")
    except OSError:
        return _FALLBACK_MCP_TOOL_COUNT
    count = len(re.findall(r"\.registerTool\s*\(", text))
    return count or _FALLBACK_MCP_TOOL_COUNT

PLACEHOLDER_URLS = {
    "",
    "custom endpoint",
    "custom endpoints",
    "custom webhooks",
    "custom cluster endpoints",
    "custom gateway",
    "tracing / observability",
    "evaluation registry",
    "self-hosted / enterprise",
    "region-dependent",
    "open alpha",
    "oauth device flow (copilot subscription)",
    "post /v1/chat/completions",
}

CATEGORY_SECTIONS = [
    ("Frontier", "Frontier labs", "Companies that train their own foundation models."),
    ("IaaS", "Inference platforms", "Hosted open-weight models — usually cheaper and faster."),
    ("Sovereign / Cloud", "Cloud and enterprise", "Azure, Bedrock, Vertex, and regional clouds."),
    ("Gateway", "Gateways and routers", "One key, many upstream providers."),
    ("Aggregator", "Aggregators", "Multi-vendor catalogs under one bill."),
    ("OAuth", "OAuth and IDE", "Claude Code, Codex, Cursor, Copilot, and similar subscriptions."),
    ("No-auth", "Public endpoints", "Endpoints that work without an API key (rate limits apply)."),
    ("Search", "Search APIs", "Web search, fetch, and crawl."),
    ("Audio", "Audio", "Speech-to-text and text-to-speech."),
    ("Image / Video", "Image and video", "Image and video generation APIs."),
    ("Cloud Agent", "Cloud agents", "Hosted coding agents (task-based, not a chat API)."),
    ("Embeddings", "Embeddings", "Retrieval embeddings and rerankers."),
    ("Specialized", "Specialized", "Task-specific APIs that do not fit the groups above."),
    ("Local", "Local and self-hosted", "Run models on your own machine."),
]
README_SKIP_CATEGORIES = {"Web Cookie"}


def is_real_url(url: str | None) -> bool:
    if not url or not isinstance(url, str):
        return False
    stripped = url.strip()
    if stripped.lower() in PLACEHOLDER_URLS:
        return False
    parsed = urlparse(stripped)
    return parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)


def slugify_name(name: str) -> str:
    s = name.lower()
    s = re.sub(r"[^a-z0-9]+", "-", s)
    return s.strip("-")


_MD_ESCAPES = str.maketrans({c: "\\" + c for c in "\\`*_[]()<>|~"})


def md_escape(text) -> str:
    """Escape contributor-controlled text for a Markdown table cell.

    Provider names/notes/model ids are untrusted input: brackets, parens,
    angle brackets, backticks and pipes must not become links, HTML, code
    spans, or extra table columns. Newlines collapse to spaces.
    """
    if text is None:
        return ""
    s = str(text).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return s.translate(_MD_ESCAPES).strip()


def md_cell(text: str | None, code: bool = False) -> str:
    if code:
        return code_cell(text)
    return md_escape(text)


def code_cell(text) -> str:
    """Inline-code cell: content is literal except backticks (which would end
    the span), pipes (which would split the table) and newlines."""
    if text is None:
        return ""
    s = str(text).replace("\r\n", " ").replace("\n", " ").replace("\r", " ").strip()
    s = s.replace("`", "'").replace("|", "\\|")
    return f"`{s}`" if s else ""


def website_link(name: str, url: str) -> str:
    # Only a real http(s) URL becomes a link; anything else (javascript:,
    # placeholders, junk) renders as plain bold text. The target is
    # percent-encoded so spaces/parens/brackets cannot break out of (...).
    if is_real_url(url):
        target = quote(url.strip(), safe=":/?#@!$&'*+,;=%-._~")
        return f"[{md_escape(name)}]({target})"
    return f"**{md_escape(name)}**"


def popular_cell(models: list) -> str:
    if not models:
        return "—"
    return ", ".join(md_escape(m) for m in models[:3])


def render_category_table(providers: list[dict]) -> str:
    lines = [
        "| Provider | API Base URL | Models | Env |",
        "|----------|--------------|--------|-----|",
    ]
    for p in providers:
        url = p.get("api_base_url") or ""
        url_cell = code_cell(url) if is_real_url(url) else md_escape(url)
        env = code_cell(p["env_variable"]) if p.get("env_variable") else "—"
        lines.append(
            f"| {website_link(p.get('name', ''), p.get('website', ''))} | {url_cell} | {popular_cell(p.get('popular_models') or [])} | {env} |"
        )
    return "\n".join(lines)


def load_mcp_section() -> str:
    """The MCP server section lives in a plain Markdown template (no f-string escaping)."""
    if not MCP_SECTION_FILE.exists():
        raise FileNotFoundError(f"missing README template: {MCP_SECTION_FILE}")
    text = MCP_SECTION_FILE.read_text(encoding="utf-8").strip()
    return text.replace("{{TOOL_COUNT}}", str(mcp_tool_count())) + "\n\n"


def load_star_history_section() -> str:
    """Star History chart at the bottom of the README."""
    if not STAR_HISTORY_FILE.exists():
        raise FileNotFoundError(f"missing README template: {STAR_HISTORY_FILE}")
    text = STAR_HISTORY_FILE.read_text(encoding="utf-8").strip()
    return "\n" + text + "\n"


def generate_readme(providers: list[dict], model_count: int) -> str:
    known_categories = {key for key, _t, _b in CATEGORY_SECTIONS} | README_SKIP_CATEGORIES
    unknown = sorted({p.get("category") for p in providers} - known_categories)
    if unknown:
        # Never silently drop a provider from the README.
        raise ValueError(f"unknown provider categories (add a section or fix data): {unknown}")
    counts: dict[str, int] = defaultdict(int)
    by_cat: dict[str, list[dict]] = defaultdict(list)
    for p in providers:
        counts[p["category"]] += 1
        by_cat[p["category"]].append(p)
    total = len(providers)
    cookie_n = counts.get("Web Cookie", 0)

    cat_rows = ["| Category | Count |", "|----------|-------|"]
    for key, title, _blurb in CATEGORY_SECTIONS:
        n = counts.get(key, 0)
        if n:
            cat_rows.append(f"| [{title}](#{slugify_name(title)}) | {n} |")
    if cookie_n:
        cat_rows.append(f"| Web cookie adapters (in data only) | {cookie_n} |")
    cat_rows.append(f"| **Total** | **{total}** |")

    sections = []
    for key, title, blurb in CATEGORY_SECTIONS:
        items = by_cat.get(key) or []
        if not items or key in README_SKIP_CATEGORIES:
            continue
        sections.append(f"## {title}\n\n{blurb}\n\n{render_category_table(items)}\n")

    cookie_note = ""
    if cookie_n:
        cookie_note = (
            f"\nUnofficial **web-cookie / browser-session** adapters ({cookie_n}) stay in "
            f"`data/providers.json` so they do not clutter this page. List them with "
            f"`python llm_lookup.py --category \"Web Cookie\"`.\n"
        )

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    # The count sums per-provider lists, so the same model id offered by
    # several providers is counted several times: label it honestly.
    models_bit = f"{model_count:,} provider–model entries · " if model_count else ""
    mcp_section = load_mcp_section()
    star_history_section = load_star_history_section()

    return f"""# All AI providers

**{total} providers** · {models_bit}API URLs, env vars, and model names in one place.

Always confirm endpoints against official docs. To add or correct a provider so the pull request can auto-merge, see [docs/contributing.md](docs/contributing.md) (coding agents: [AGENTS.md](AGENTS.md)). Updated {now}.

**New:** use this catalog from any AI agent with the [MCP server](#mcp-server): `npx -y all-ai-provider-list-mcp`.

{mcp_section}## Quick start

Most APIs are OpenAI-compatible. You only change `base_url` and `api_key`:

```python
import os
from openai import OpenAI

client = OpenAI(
    base_url="https://api.groq.com/openai/v1",
    api_key=os.environ["GROQ_API_KEY"],
)
print(client.chat.completions.create(
    model="llama-3.3-70b-versatile",
    messages=[{{"role": "user", "content": "Hello!"}}],
).choices[0].message.content)
```

Look up any provider from this repo (no extra packages):

```bash
python llm_lookup.py groq
python llm_lookup.py groq --models
python llm_lookup.py --category Gateway
python llm_lookup.py --search-model kimi
```

Hosted gateways that bill many models on one key: [OpenRouter](https://openrouter.ai), [Portkey](https://portkey.ai).

## Use these providers with one key

[WowRouter](https://github.com/foisalislambd/wowrouter) ([`wowrouter`](https://www.npmjs.com/package/wowrouter), [`@foisalislambd/wowrouter`](https://github.com/foisalislambd/wowrouter)) runs on your computer. You save each provider's API key in its local panel, turn models on, and create one router key. Cursor, Claude Code, Codex, Continue, Cline, and any other coding agent that accepts a custom OpenAI base URL then talk to that single address. Provider keys stay in WowRouter. The agent only sees the router key.

The router listens on this machine only, at `http://127.0.0.1:8787`. It does not sell model access. A call goes through after you have saved that provider's key and switched the model on. A public model id is `provider/model`, such as `openai/gpt-4o-mini`. WowRouter rewrites that to the id the provider expects.

Node.js 20 or newer:

```bash
npm install -g wowrouter
wowrouter
```

`npm install -g airoute` and the `airoute` command are the same program. The same release is also published as `@foisalislambd/wowrouter` and `@foisalislambd/airoute` on GitHub Packages. Desktop builds are on the [GitHub releases](https://github.com/foisalislambd/wowrouter/releases). Docker uses the same panel and API, still bound to this computer:

```bash
docker run -d --name wowrouter \\
  -p 127.0.0.1:8787:8787 \\
  -v wowrouter:/data \\
  foisalislambd/wowrouter:latest
```

Then:

1. Open the panel at `http://127.0.0.1:8787`.
2. Under **Providers**, paste a provider API key and turn on the models you want.
3. Under **API keys**, create a router key. It is shown once and starts with `sk-airoute-`.
4. In the coding agent, set the OpenAI base URL to `http://127.0.0.1:8787/v1` and the API key to that router key. Include `/v1`. The agent appends `/chat/completions` itself.

```python
import os
from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:8787/v1",
    api_key=os.environ["WOWROUTER_API_KEY"],
)
print(client.chat.completions.create(
    model="openai/gpt-4o-mini",
    messages=[{{"role": "user", "content": "Hello!"}}],
).choices[0].message.content)
```

`WOWROUTER_API_KEY` is the router key from the panel, not a provider key. If the first chat model fails, a chain created on the **Fallback** page is called as `fallback/your-name`. Guides for the panel, Cursor, and the API are in the [WowRouter docs](https://github.com/foisalislambd/wowrouter/tree/main/docs).

## Categories

{chr(10).join(cat_rows)}
{cookie_note}
{chr(10).join(sections)}
## Pick a provider

| Goal | Start here |
|------|------------|
| Best reasoning | OpenAI, Anthropic, Gemini |
| Low cost / open models | Groq, DeepInfra, Together, SiliconFlow |
| One API, many models | WowRouter (local, your own keys), OpenRouter, Portkey |
| EU / GDPR | Mistral, Nebius, Scaleway, OVHcloud |
| Code agents | Claude Code, Codex, Cursor, Moonshot Kimi |
| Offline | Ollama, LM Studio, vLLM |

Env var names are in the tables above and in `python llm_lookup.py <slug>`.

## Contributing

A pull request that only adds `data/providers/<slug>.json`, or edits a provider file you originally added, and that passes **Check provider PR**, is squash-merged automatically. There is no required PR title, label, or one-provider limit. Any other path, a delete or rename, or an edit to someone else's provider stays open for a maintainer.

Do not edit this README, `data/providers.json`, `data/static_models.json`, `data/models.json`, or `data/id_map.json`, and do not add an `id` field. The catalog build assigns the id and rewrites those files after merge.

Step-by-step, the file schema, a copy-paste example, and the full list of auto-merge blockers: [docs/contributing.md](docs/contributing.md). Coding agents should follow [AGENTS.md](AGENTS.md).

```bash
python llm_lookup.py <slug> --models
```

## License

MIT. Not affiliated with any listed provider.
{star_history_section}"""


def load_static() -> dict[str, list[str]]:
    if not STATIC_FILE.exists():
        return {}
    data = json.loads(STATIC_FILE.read_text(encoding="utf-8"))
    providers = data.get("providers", data) if isinstance(data, dict) else {}
    return providers if isinstance(providers, dict) else {}


def compute_model_count(providers: list[dict], static: dict[str, list[str]]) -> int:
    """Sum of per-provider model lists (provider–model entries, not unique ids).

    The popular_models fallback applies only when a provider has no static
    list at all; an intentionally empty static list counts as zero.
    """
    total = 0
    for row in providers:
        slug = row.get("slug")
        if slug in static:
            ids = static[slug]
        else:
            ids = row.get("popular_models") or []
        total += len(ids) if isinstance(ids, list) else 0
    return total


def atomic_write_text(path: Path, text: str) -> None:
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


def main() -> int:
    try:
        providers = json.loads(PROVIDERS_FILE.read_text(encoding="utf-8"))
        static = load_static()
        if not isinstance(providers, list):
            raise ValueError("data/providers.json must be an array")
        model_count = compute_model_count(providers, static)
        readme = generate_readme(providers, model_count)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, KeyError) as exc:
        print(f"generate_readme failed: {exc}", file=sys.stderr)
        return 1
    atomic_write_text(README_FILE, readme)
    print(f"Wrote {README_FILE} ({len(providers)} providers)")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
