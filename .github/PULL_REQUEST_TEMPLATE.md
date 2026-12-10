## What does this PR do?

- [ ] Adds one or more new `data/providers/<slug>.json` files
- [ ] Updates a provider file I originally added
- [ ] Updates someone else's provider, or deletes/renames a file (maintainer review, not auto-merged)
- [ ] Something else (please describe)

## Auto-merge

Auto-merge only runs when **every** changed file is `data/providers/<slug>.json` (`added` or `modified`) and **Check provider PR** is green on the head commit. The pull request must be ready for review, not a draft. No title, body, or label is required.

Edits auto-merge only if the GitHub account that opens this pull request is the account that originally added that file. Files from the one-file split were added by `@cryptodeta`.

Do not edit `README.md`, `data/providers.json`, `data/static_models.json`, `data/models.json`, or `data/id_map.json`. Do not include an `id` field. The env var key is `env_variable`.

Full rules, schema, and a copy-paste example: [docs/contributing.md](docs/contributing.md). Coding agents: [AGENTS.md](AGENTS.md).

## Checklist

- [ ] `python scripts/validate.py` prints `OK`
- [ ] Filename is `data/providers/<slug>.json` and matches `slug` (`^[a-z0-9][a-z0-9._-]*$`)
- [ ] Required fields only, plus optional `aliases`, `popular_models`, `models`, `env_variable`
- [ ] `category` is one of the allowed values and `openai_compatible` is a JSON boolean
- [ ] Official website, a real `api_base_url`, and at least one real model id
- [ ] No API keys, secrets, or `.env` files
- [ ] Diff contains no other paths
