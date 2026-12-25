# Contributing

The source of truth for a provider is one file: `data/providers/<slug>.json`. A pull request that only adds those files, or edits a file you originally added, and that passes the **Check provider PR** workflow, is squash-merged by **Auto-merge provider PR**. Nothing else is auto-merged. Coding agents should follow [`AGENTS.md`](AGENTS.md). [`docs/contributing.md`](docs/contributing.md) is a short pointer page to this guide (CI error text and the README link there); this file is the canonical, full version.

`README.md`, `data/providers.json`, `data/static_models.json`, `data/models.json`, and `data/id_map.json` are generated on `main` after merge. Do not edit them, and do not put an `id` in the provider file. The slug is the identifier. The catalog build assigns the next numeric id (`max + 1`, new slugs in sorted order). In the README the provider is appended to the end of its category table.

Auto-merge does not review whether the website, URL, or model ids are real. It only checks the rules below. Published entries are whatever you put in the JSON.

## Open a pull request that auto-merges

1. Start from the latest `main`. Create a branch. Open the pull request against `main` (the default branch).
2. Search existing slugs before you add one. `python llm_lookup.py <name>` matches slug, name, then alias. The filename and the `slug` field must be the same unused slug.
3. Add or edit **only** `data/providers/<slug>.json`. One provider per file. Several new provider files in one pull request are allowed. There is no one-provider-per-PR limit.
4. Use the schema and example below. Do not invent fields (`id`, `docs`, `env_var`, `description`, `api_key`, and anything else not in the table are rejected). The env var field is `env_variable`.
5. Run `python scripts/validate.py` locally. It must print `OK`. Do not commit files produced by `scripts/build.py`, `scripts/generate_readme.py`, or `scripts/sync_models.py`. You can run the build locally to preview, then leave those files unstaged.
6. Open the pull request as **ready for review**. Drafts are never auto-merged. No label is required, and no label opts you in or out. A clear title such as `Add Example Provider` is appreciated: the squash commit title is the PR title plus `(#N)`. The title, body, and labels are not checked.
7. Wait for **Check provider PR** / `validate` to succeed on the current head commit. Auto-merge runs only after that workflow finishes green, then squash-merges and dispatches **Build catalog**. A `GITHUB_TOKEN` merge does not itself trigger push workflows; the auto-merge script starts the catalog build.
8. If you push another commit, the head SHA changes and auto-merge waits for a new green check on that SHA. Leave the branch alone once the check is green.

First-time contributors: GitHub will not run workflows on a fork pull request until a maintainer approves them. Until `validate` is green on your head SHA, auto-merge does not start. Approving Actions is a maintainer step. Pushing more commits does not replace it. If you need a human to look first, open the pull request as a draft.

## Copy-paste example

Create `data/providers/example-provider.json` (the filename must match `slug`). Replace every value. Do not submit this sample as-is.

```json
{
  "name": "Example Provider",
  "slug": "example-provider",
  "aliases": ["example"],
  "category": "Gateway",
  "website": "https://example.com",
  "api_base_url": "https://api.example.com/v1",
  "popular_models": ["example-model-a", "example-model-b"],
  "env_variable": "EXAMPLE_PROVIDER_API_KEY",
  "openai_compatible": true,
  "notes": "One sentence on what the endpoint is.",
  "models": ["example-model-a", "example-model-b", "example-model-c"]
}
```

`popular_models` is the short list in the README (the table shows the first three). `models` is the full list written to `data/static_models.json`. You may omit `models` and put the ids you know in `popular_models`. You may omit `aliases`, `popular_models`, `env_variable`, and `models`. You may not omit the required fields.

## File schema

`scripts/validate.py` checks every file in `data/providers/*.json`, not only your diff. Invalid JSON, a duplicate key, a duplicate slug, or an alias collision fails the whole check.

| Field | Required | Rule |
| --- | --- | --- |
| `name` | yes | Non-empty string. |
| `slug` | yes | String matching `^[a-z0-9][a-z0-9._-]*$`: lowercase letters, digits, `.`, `_`, `-`, starting with a letter or digit. Must equal the filename stem. Unique across the catalog. |
| `category` | yes | One of the categories below, exact spelling. |
| `website` | yes | String. Use the official `https://` URL. The checker does not fetch it. |
| `api_base_url` | yes | String. Use the real API base. The checker does not fetch it. |
| `openai_compatible` | yes | JSON boolean `true` or `false`, not the string `"true"`. |
| `notes` | yes | String. A short factual description. The key must be present; the checker does not require it to be non-empty. |
| `aliases` | no | List of non-empty strings. Compared case-insensitively, after trimming, and must not repeat an alias already used by another provider. |
| `popular_models` | no | List of non-empty strings. |
| `models` | no | List of non-empty strings. This list, when present, is what goes into `data/static_models.json`. |
| `env_variable` | no | String or `null`. Not `env_var`. |
| `id` | forbidden | Numeric ids are assigned after merge. |

No other keys are allowed. Lists may be empty, but every item must be a non-empty string. The file must be one JSON object, UTF-8, with no duplicate keys.

### Categories

`Frontier`, `IaaS`, `Sovereign / Cloud`, `Gateway`, `Aggregator`, `OAuth`, `Web Cookie`, `No-auth`, `Search`, `Audio`, `Image / Video`, `Cloud Agent`, `Embeddings`, `Specialized`, `Local`.

`Web Cookie` entries stay in the JSON catalog and are left out of the README category tables.

### Slug examples

Allowed: `groq`, `11book`, `cloudflare-workers-ai`. Rejected: `Groq` (uppercase), `-groq` (must start with a letter or digit), `my provider` (space), `foo/bar` (slash). A nested path such as `data/providers/extra/foo.json` is ignored by the catalog and is not auto-merged.

## What blocks auto-merge

### Check provider PR fails

The auto-merge workflow does not start unless **Check provider PR** completes with success. The check fails when:

- Any provider file is invalid JSON, has duplicate keys, or breaks the schema above (including files already on your branch).
- The filename is not `data/providers/<slug>.json` for that file's `slug`.
- A slug is duplicated, or an alias collides with another provider's alias.
- The pull request also edits a generated file: `README.md`, `data/providers.json`, `data/static_models.json`, `data/models.json`, or `data/id_map.json`.

Other paths (docs, scripts, workflows, `mcp/`) do **not** fail this check. They do fail the auto-merge allowlist below, with no bot comment.

The job log is the error list. It ends with a pointer back to `docs/contributing.md`.

### Auto-merge skips after a green check

`scripts/auto_merge_provider_pr.sh` runs on `main` from the GitHub API. It does not check out or run the pull request's code. It skips the merge when:

- The pull request is a draft, closed, already merged, or its head SHA is no longer the SHA that was validated.
- No open pull request has that head SHA, or more than one open pull request shares it.
- The `validate` check on that SHA is missing or not successful.
- Any changed file is outside `data/providers/<name>.json` (no extra directory). This includes `README.md`, docs, scripts, workflows, images, lockfiles, and `mcp/`. This skip does not post a comment.
- A provider file is deleted, renamed, or copied (any status other than `added` or `modified`). The bot comments and leaves the pull request for review.
- A `modified` file was originally added by someone else. The original adder is the GitHub login on the **oldest commit on the default branch** that touches that path. Files created in the one-file-per-provider split belong to that split commit's author (`@cryptodeta`), so updates to those files are not auto-merged. The bot comments with the path and that login. The same happens when the oldest commit has no linked GitHub login, or the path is not on the default branch.
- The merge API rejects the pull request (for example a conflict). That fails the workflow instead of commenting. Update the branch from `main` and let the check run again.

The login compared for edits is the GitHub user who **opened** the pull request, not the git email on your new commits. A follow-up edit auto-merges only when that opener is the same account as the original adder. Adding a new file has no author restriction.

## What does not block auto-merge

These are not checked. Do not add them to try to satisfy the bot.

- Pull request title, body, or labels. The template checklist is for humans.
- How many new `data/providers/*.json` files the pull request adds.
- Whether `popular_models` or `models` is non-empty. Include at least one real model id anyway so the entry is useful.
- Whether `website` or `api_base_url` is a URL. Use real `https://` URLs anyway.
- Issue links, signed commits, or a particular branch name.

## Edits that need a maintainer

Open the pull request anyway. It stays open, and for a delete, rename, or an edit to someone else's file the bot explains why.

Correcting a provider you did not add is a normal contribution. It is just not auto-merged. Do not re-add the provider under a new slug to get around that.

## Local checks

```bash
python scripts/validate.py
python scripts/build.py
python llm_lookup.py example-provider --models
```

Do not commit the files the build rewrites.

```bash
python llm_lookup.py groq
python llm_lookup.py groq --models
python llm_lookup.py --category Gateway
python llm_lookup.py --search-model kimi
```

Lookup order: exact slug, then exact name, then alias, then partial match.

## MCP server

The MCP server lives in [`mcp/`](mcp/). It reads the generated `data/*.json` from `main`, so a merged provider shows up in the MCP tools without a new npm release. The MCP section of the README comes from `scripts/templates/mcp_section.md`. Edit that file, not `README.md`. Changes under `mcp/` are checked by **MCP server CI** and are never auto-merged.

## Checklist

- Official website and a verified `api_base_url`
- At least one real model id in `popular_models` and/or `models`
- `category` and `openai_compatible` match the provider
- No API keys, secrets, or `.env` files
- Filename is `data/providers/<slug>.json` and matches `slug`
- No `id` field and no extra keys
- `python scripts/validate.py` prints `OK`
- The pull request diff is only those provider files, and it is not a draft
