# Agent instructions

Use this file when you add or update a provider in this repository. The auto-merge rules are enforced by `.github/workflows/check-pr.yml` (`python scripts/validate.py`) and `.github/workflows/auto-merge-provider-pr.yml` (`scripts/auto_merge_provider_pr.sh`). Do not change those workflows or scripts to make a provider pull request merge. Humans: the same rules are in [`CONTRIBUTING.md`](CONTRIBUTING.md) and [`docs/contributing.md`](docs/contributing.md).

## What to do

1. Branch from the latest `main`. Open the pull request against `main`.
2. Change only files that match `data/providers/<slug>.json` in that directory (no subdirectory). Adding several new provider files in one pull request is allowed. There is no one-provider-per-PR limit.
3. To add a provider, create `data/providers/<slug>.json`. `<slug>` must match `^[a-z0-9][a-z0-9._-]*$`, must equal the `slug` field, and must not already exist. Check with `python llm_lookup.py <name>` (slug, then name, then alias, then partial match).
4. To update a provider, edit that existing file only if the GitHub account opening the pull request is the account that originally added it (see blockers). Otherwise still open the pull request, and expect a maintainer review instead of auto-merge. Do not copy the provider to a new slug to dodge that.
5. Run `python scripts/validate.py`. It must print `OK`. Do not commit `README.md`, `data/providers.json`, `data/static_models.json`, `data/models.json`, or `data/id_map.json`. Do not run `scripts/sync_models.py` as part of the pull request. A local `python scripts/build.py` is only a preview: leave its output unstaged.
6. Open the pull request **ready for review**, not as a draft. Title, body, and labels are not checked. A title like `Add Example Provider` is enough; the squash commit uses that title plus `(#N)`.
7. Stop after **Check provider PR** is green on the head SHA. Another push changes the SHA and auto-merge waits for a new run. Do not merge it yourself.

First-time fork contributors: GitHub does not run the check until a maintainer approves Actions. Auto-merge cannot start before that green `validate` job. Do not treat a pending or empty workflow as a schema failure.

## Copy-paste example

Save as `data/providers/example-provider.json`. Replace every value. Do not submit the sample unchanged.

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

Required keys: `name` (non-empty string), `slug`, `category`, `website` (string), `api_base_url` (string), `openai_compatible` (JSON `true` or `false`, not `"true"`), `notes` (string).

Optional keys: `aliases`, `popular_models`, `models` (each a list of non-empty strings), `env_variable` (string or `null`). The name is `env_variable`, not `env_var`.

Forbidden: `id` and any key not listed here (`docs`, `description`, `api_key`, `pricing`, …). One JSON object, UTF-8, no duplicate keys.

`popular_models` is the README list (first three are shown). `models`, when present, is the full list copied into `data/static_models.json`. Omit `models` if you only know a few ids and put those in `popular_models`. Include at least one real model id even though the checker allows empty lists. Use real `https://` URLs even though the checker does not fetch them. Put no secrets in the file.

Categories, exact strings: `Frontier`, `IaaS`, `Sovereign / Cloud`, `Gateway`, `Aggregator`, `OAuth`, `Web Cookie`, `No-auth`, `Search`, `Audio`, `Image / Video`, `Cloud Agent`, `Embeddings`, `Specialized`, `Local`.

Aliases are unique across providers, case-insensitively, after trimming. Slugs are unique.

After merge, **Build catalog** assigns `max(id)+1` (new slugs in sorted order) and regenerates the README and combined JSON. You never choose the id. The README entry goes at the end of that category's table.

## What blocks auto-merge

**Check provider PR fails** (auto-merge never starts):

- Invalid JSON, duplicate keys, missing required field, unknown field, or `id` present, in any provider file on the branch.
- `slug` does not match the filename or the slug pattern. `11book` is valid. `Groq`, `-groq`, `my provider`, and `foo/bar` are not.
- `category` is not in the list above. `openai_compatible` is not a boolean. A list field contains a non-string or a blank string.
- Duplicate slug, or an alias already used by another provider.
- The diff touches `README.md`, `data/providers.json`, `data/static_models.json`, `data/models.json`, or `data/id_map.json`.

**Green check, but the merge script skips:**

- Draft, closed, already merged, or the head moved after validation.
- Zero changed files, or more than one open pull request with the same head SHA.
- Any path other than `data/providers/<file>.json`. Docs, scripts, workflows, images, and `mcp/` skip auto-merge and do not get a bot comment. Do not "also update the README."
- Delete, rename, or copy of a provider file. The bot comments.
- Edit of a file you did not originally add. The original adder is the GitHub login on the oldest commit on the default branch for that path. Providers from the one-file split were added by `@cryptodeta`; editing them is manual review. The bot comments. The account that opens the pull request must be that login. A different bot account or git email does not count.
- Merge conflict or another merge-API rejection. Update from `main` and wait for a new green check.

## What not to do

- Do not edit generated files, workflows, or validators so the pull request will pass.
- Do not add a label, a special title prefix, or an `id` because you think the bot requires it.
- Do not reformat unrelated provider files.
- Do not open the pull request as a draft if you want it to auto-merge.
