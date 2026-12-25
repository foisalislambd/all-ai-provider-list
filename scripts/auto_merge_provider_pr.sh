#!/usr/bin/env bash
# Auto-merge a provider PR after "Check provider PR" succeeds.
#
# Runs in a workflow_run job on the default branch. Uses the GitHub API only:
# it never checks out or executes the pull request's code (forks included).
#
# Required env:
#   GH_TOKEN or GITHUB_TOKEN
#   REPO       owner/name
#   HEAD_SHA   validated head commit of the PR
#
# Optional:
#   DRY_RUN=1  evaluate but do not merge or comment
set -euo pipefail

REPO="${REPO:?REPO is required}"
HEAD_SHA="${HEAD_SHA:?HEAD_SHA is required}"
DRY_RUN="${DRY_RUN:-0}"

# Auto-merge is for small provider additions/edits. Anything bigger goes to
# a maintainer, however green its checks are.
MAX_CHANGED_FILES=50
MAX_ADDITIONS=20000

log() { printf '%s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

skip() {
  log "skip: $*"
  exit 0
}

# gh api --paginate --slurp returns an array of pages. Flatten array-pages or
# object pages that wrap a named array (e.g. check_runs).
pages() {
  gh api --paginate --slurp "$@"
}

flatten_array_pages() {
  pages "$1" | jq -c 'if length == 0 then [] elif (.[0] | type) == "array" then (add // []) else [.[]] end'
}

# Post a bot comment, at most once per kind per PR. Retried/retriggered runs
# must not spam the PR with the same explanation. Returns non-zero if the
# comment could not be checked for or posted.
comment_pr() {
  local number="$1"
  local kind="$2"
  local body="$3"
  local marker="<!-- auto-merge-provider-pr:${kind} -->"
  if [[ "$DRY_RUN" == "1" ]]; then
    return 0
  fi
  local existing
  if ! existing="$(flatten_array_pages "repos/${REPO}/issues/${number}/comments?per_page=100")"; then
    log "warning: could not list comments on PR #${number}; not posting to avoid duplicates"
    return 1
  fi
  if jq -e --arg marker "$marker" 'any(.[]; (.body // "") | contains($marker))' <<<"$existing" >/dev/null; then
    log "comment already present on PR #${number} (${kind}); not posting again"
    return 0
  fi
  gh pr comment "$number" --repo "$REPO" --body "${body}

${marker}"
}

# The PR title becomes the squash commit title on main. Strip anything that
# would act on the repo when it lands there: [skip ci] would suppress the
# catalog rebuild, "Fixes #N" would close an unrelated issue, and
# @mentions would ping people from a bot commit.
sanitize_title() {
  local title="$1"
  title="$(printf '%s' "$title" | LC_ALL=C tr -d '\001-\037\177')"
  title="$(printf '%s' "$title" | sed -E 's/\[(skip ci|ci skip|no ci|skip actions|actions skip)\]//Ig')"
  title="$(printf '%s' "$title" | sed -E 's/\b(fix(e[sd])?|close[sd]?|resolve[sd]?)[[:space:]]*:?[[:space:]]*([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)?#[0-9]+//Ig')"
  title="$(printf '%s' "$title" | sed -E 's/@([A-Za-z0-9_-]+)/\1/g')"
  title="$(printf '%s' "$title" | sed -E 's/[[:space:]]+/ /g; s/^ //; s/ $//')"
  title="${title:0:200}"
  title="$(printf '%s' "$title" | sed -E 's/ $//')"
  if [[ -z "$title" ]]; then
    title="Add or update provider"
  fi
  printf '%s' "$title"
}

# --- locate the open PR whose head is exactly HEAD_SHA ---
# workflow_run.pull_requests is often empty for fork PRs, so search by SHA.
pr_json="$(
  flatten_array_pages "repos/${REPO}/pulls?state=open&per_page=100" \
    | jq -c --arg sha "$HEAD_SHA" '[.[] | select(.head.sha == $sha)]'
)"

pr_count="$(jq -r 'length' <<<"$pr_json")"
if [[ "$pr_count" -eq 0 ]]; then
  # Fallback: PRs associated with the commit (covers some timing/search gaps).
  # This endpoint 422s on an unknown SHA; treat that as "no PR".
  set +e
  fallback_out="$(flatten_array_pages "repos/${REPO}/commits/${HEAD_SHA}/pulls" 2>/dev/null)"
  fallback_status=$?
  set -e
  if [[ "$fallback_status" -eq 0 && -n "$fallback_out" ]]; then
    pr_json="$(jq -c --arg sha "$HEAD_SHA" '[.[] | select(.state == "open" and .head.sha == $sha)]' <<<"$fallback_out")"
    pr_count="$(jq -r 'length' <<<"$pr_json")"
  fi
fi

if [[ "$pr_count" -eq 0 ]]; then
  skip "no open PR with head SHA ${HEAD_SHA}"
fi
if [[ "$pr_count" -gt 1 ]]; then
  skip "multiple open PRs share head SHA ${HEAD_SHA}; needs manual review"
fi

pr="$(jq -c '.[0]' <<<"$pr_json")"
pr_number="$(jq -r '.number' <<<"$pr")"

# Re-read the PR so we do not merge a newer head than the one we validated,
# and so base/changed-file counts come from the authoritative object.
fresh="$(gh api "repos/${REPO}/pulls/${pr_number}")"
pr_url="$(jq -r '.html_url' <<<"$fresh")"
pr_title="$(jq -r '.title' <<<"$fresh")"
pr_author="$(jq -r '.user.login' <<<"$fresh")"
fresh_sha="$(jq -r '.head.sha' <<<"$fresh")"
fresh_state="$(jq -r '.state' <<<"$fresh")"
fresh_draft="$(jq -r '.draft' <<<"$fresh")"
fresh_base_ref="$(jq -r '.base.ref // empty' <<<"$fresh")"
fresh_changed_files="$(jq -r '.changed_files // empty' <<<"$fresh")"
fresh_additions="$(jq -r '.additions // empty' <<<"$fresh")"

log "candidate: ${pr_url} by @${pr_author} (head ${HEAD_SHA})"

if [[ "$fresh_state" != "open" ]]; then
  skip "PR #${pr_number} is no longer open"
fi
if [[ "$fresh_draft" == "true" ]]; then
  skip "PR #${pr_number} is a draft"
fi
if [[ "$fresh_sha" != "$HEAD_SHA" ]]; then
  skip "PR #${pr_number} head moved to ${fresh_sha}; waiting for a new validate run"
fi

# Only PRs targeting the default branch may auto-merge. A PR stacked on
# another branch could otherwise land unreviewed content on that branch
# (and from there into main) on the strength of a green validate check.
default_branch="$(gh api "repos/${REPO}" --jq '.default_branch // empty')"
if [[ -z "$default_branch" ]]; then
  die "could not determine the default branch of ${REPO}"
fi
if [[ "$fresh_base_ref" != "$default_branch" ]]; then
  skip "PR #${pr_number} targets '${fresh_base_ref}', not the default branch '${default_branch}'"
fi

# --- checks must be green for this exact SHA ---
# Job name in .github/workflows/check-pr.yml is "validate", and it must be
# the GitHub Actions run of it: a same-named check from another app proves
# nothing. Every other check on the SHA must also be finished and not
# failed; a pending one skips this run (the auto-merge workflow retriggers
# when that workflow completes).
checks_json="$(
  pages "repos/${REPO}/commits/${HEAD_SHA}/check-runs?per_page=100" \
    | jq -c '[.[].check_runs[]]'
)"
check_ok="$(
  jq -r '
    map(select(.name == "validate" and .app.slug == "github-actions"))
    | if length == 0 then "missing"
      elif all(.status == "completed" and .conclusion == "success") then "ok"
      else "not-green"
      end
  ' <<<"$checks_json"
)"
if [[ "$check_ok" != "ok" ]]; then
  skip "validate check is ${check_ok} for ${HEAD_SHA}"
fi

other_pending="$(
  jq -r '
    [.[] | select((.name == "validate" and .app.slug == "github-actions") | not)
         | select(.status != "completed") | .name]
    | join(", ")
  ' <<<"$checks_json"
)"
if [[ -n "$other_pending" ]]; then
  skip "other checks still pending for ${HEAD_SHA}: ${other_pending}"
fi

other_failed="$(
  jq -r '
    [.[] | select((.name == "validate" and .app.slug == "github-actions") | not)
         | select(.conclusion == "failure" or .conclusion == "cancelled"
                  or .conclusion == "timed_out" or .conclusion == "action_required"
                  or .conclusion == "startup_failure" or .conclusion == "stale")
         | "\(.name) (\(.conclusion))"]
    | join(", ")
  ' <<<"$checks_json"
)"
if [[ -n "$other_failed" ]]; then
  skip "other checks failed for ${HEAD_SHA}: ${other_failed}"
fi

# --- file allowlist from the Pull Request Files API ---
# That API returns at most 3000 files. If the PR's own changed_files count
# disagrees with what we were given, the allowlist below would be checking
# a truncated subset, so fail closed to manual review.
if [[ -z "$fresh_changed_files" || -z "$fresh_additions" ]]; then
  skip "PR #${pr_number} has no changed_files/additions count; needs manual review"
fi
files_json="$(flatten_array_pages "repos/${REPO}/pulls/${pr_number}/files?per_page=100")"
file_count="$(jq -r 'length' <<<"$files_json")"
if [[ "$file_count" -eq 0 ]]; then
  skip "PR #${pr_number} has no changed files"
fi
if [[ "$file_count" -ne "$fresh_changed_files" ]]; then
  skip "PR #${pr_number} changed_files=${fresh_changed_files} but the files API returned ${file_count}; needs manual review"
fi

allow_re='^data/providers/[^/]+\.json$'
bad_paths="$(
  jq -r --arg re "$allow_re" '
    .[] | .filename, (.previous_filename // empty)
    | select(test($re) | not)
  ' <<<"$files_json"
)"
if [[ -n "$bad_paths" ]]; then
  skip "PR #${pr_number} touches files outside data/providers/*.json:"$'\n'"${bad_paths}"
fi

bad_status="$(
  jq -r '
    .[] | select(.status != "added" and .status != "modified")
    | "\(.status) \(.filename)"
  ' <<<"$files_json"
)"
if [[ -n "$bad_status" ]]; then
  log "skip: PR #${pr_number} deletes or renames provider files; leaving it for manual review:"$'\n'"${bad_status}"
  comment_pr "$pr_number" "delete-or-rename" "$(cat <<COMMENT
This PR was **not auto-merged** because it deletes or renames a provider file. Auto-merge only applies to adding a new \`data/providers/<slug>.json\` or editing a file you originally added. A maintainer will review it.
COMMENT
)" || log "warning: could not comment on PR #${pr_number}"
  exit 0
fi

if [[ "$fresh_changed_files" -gt "$MAX_CHANGED_FILES" || "$fresh_additions" -gt "$MAX_ADDITIONS" ]]; then
  log "skip: PR #${pr_number} is too large for auto-merge (${fresh_changed_files} files, ${fresh_additions} additions)"
  comment_pr "$pr_number" "too-large" "$(cat <<COMMENT
This PR was **not auto-merged** because it is larger than the auto-merge limit (${MAX_CHANGED_FILES} files / ${MAX_ADDITIONS} added lines; this PR has ${fresh_changed_files} files and ${fresh_additions} added lines). A maintainer will review it.
COMMENT
)" || log "warning: could not comment on PR #${pr_number}"
  exit 0
fi

# --- edits to an existing file: only the original adder may auto-merge ---
# The original adder is the GitHub login on the most recent default-branch
# commit that *added* that path (a file deleted and re-added belongs to
# whoever re-added it, not to its first-ever author). Files created in the
# one-file-per-provider split all belong to that migration commit, so
# updates to those need a review.
modified_files="$(jq -r '.[] | select(.status == "modified") | .filename' <<<"$files_json")"
foreign_edits=()
while IFS= read -r path; do
  [[ -z "$path" ]] && continue
  encoded="$(jq -nr --arg p "$path" '$p | @uri')"
  # Commits API returns newest first.
  history="$(
    flatten_array_pages "repos/${REPO}/commits?path=${encoded}&per_page=100"
  )"
  adder=""
  checked=0
  while IFS= read -r commit_sha; do
    [[ -z "$commit_sha" ]] && continue
    checked=$((checked + 1))
    if [[ "$checked" -gt 100 ]]; then
      break
    fi
    commit_json="$(gh api "repos/${REPO}/commits/${commit_sha}")"
    file_status="$(
      jq -r --arg p "$path" \
        '[.files[]? | select(.filename == $p)][0].status // empty' \
        <<<"$commit_json"
    )"
    if [[ "$file_status" == "added" || "$file_status" == "renamed" ]]; then
      adder="$(jq -r --arg sha "$commit_sha" \
        '[.[] | select(.sha == $sha)][0].author.login // empty' <<<"$history")"
      break
    fi
    if [[ -z "$file_status" ]]; then
      parent_count="$(jq -r '.parents | length' <<<"$commit_json")"
      files_len="$(jq -r '.files | length' <<<"$commit_json")"
      if [[ "$parent_count" -gt 1 ]]; then
        # Merge commit: the API shows no per-file diff; the commit that
        # actually added the file is further down the history.
        continue
      fi
      if [[ "$files_len" -ge 300 ]]; then
        # Commit file lists cap at 300; we cannot tell whether this
        # commit added the path. Fail closed to manual review.
        break
      fi
      # A non-merge commit in the path history that does not list the
      # path: cannot determine authorship. Fail closed.
      break
    fi
    # modified / removed / changed / copied: keep walking to older commits.
  done <<<"$(jq -r '.[].sha' <<<"$history")"

  if [[ -z "$adder" ]]; then
    foreign_edits+=("${path} (could not determine original author)")
    continue
  fi
  if [[ "$adder" != "$pr_author" ]]; then
    foreign_edits+=("${path} (added by @${adder})")
  fi
done <<<"$modified_files"

if [[ "${#foreign_edits[@]}" -gt 0 ]]; then
  listed="$(printf '%s\n' "${foreign_edits[@]}")"
  log "skip: PR #${pr_number} edits a provider originally added by someone else:"$'\n'"${listed}"
  comment_pr "$pr_number" "foreign-edit" "$(cat <<COMMENT
This PR was **not auto-merged** because it edits an existing provider file that you did not originally add:

\`\`\`
${listed}
\`\`\`

Auto-merge is limited to new \`data/providers/<slug>.json\` files and to edits of a provider you introduced. A maintainer will review this change.
COMMENT
)" || log "warning: could not comment on PR #${pr_number}"
  exit 0
fi

added_n="$(jq -r '[.[] | select(.status == "added")] | length' <<<"$files_json")"
modified_n="$(jq -r '[.[] | select(.status == "modified")] | length' <<<"$files_json")"
log "eligible: ${added_n} new file(s), ${modified_n} edit(s) by original author @${pr_author}"

if [[ "$DRY_RUN" == "1" ]]; then
  log "DRY_RUN=1: would squash-merge PR #${pr_number} and dispatch Build catalog"
  exit 0
fi

# --- squash-merge, then kick Build catalog (GITHUB_TOKEN merges do not fire push workflows) ---
commit_title="$(sanitize_title "$pr_title") (#${pr_number})"
commit_message="Auto-merged provider PR #${pr_number} by ${pr_author} after the validate check passed on ${HEAD_SHA}."
set +e
merge_out="$(
  gh api -X PUT "repos/${REPO}/pulls/${pr_number}/merge" \
    -f merge_method=squash \
    -f commit_title="$commit_title" \
    -f commit_message="$commit_message" \
    -f sha="$HEAD_SHA" 2>&1
)"
merge_status=$?
set -e

if ! jq -e '.merged == true' <<<"$merge_out" >/dev/null 2>&1; then
  message="$(jq -r '.message // .' <<<"$merge_out" 2>/dev/null || printf '%s' "$merge_out")"
  if [[ "$merge_status" -ne 0 ]] && grep -qiE 'already been merged|pull request is not open' <<<"$message"; then
    skip "PR #${pr_number} was merged by someone else: ${message}"
  fi
  die "merge of PR #${pr_number} failed: ${message}"
fi

log "merged: ${pr_url} @ $(jq -r '.sha' <<<"$merge_out")"

# The merge is done; a failure to comment or to dispatch the catalog
# rebuild must fail the job so a maintainer notices, not pass silently.
post_merge_failures=()
comment_pr "$pr_number" "merged" "$(cat <<COMMENT
Automatically squash-merged because this PR only adds or edits \`data/providers/<slug>.json\` (edits are limited to files the author originally added) and the validate check passed on \`${HEAD_SHA:0:7}\`. The catalog and README will rebuild on ${default_branch} shortly.
COMMENT
)" || post_merge_failures+=("could not comment on PR #${pr_number}")

if gh workflow run "Build catalog" --repo "$REPO" --ref "$default_branch"; then
  log "dispatched workflow: Build catalog on ${default_branch}"
else
  post_merge_failures+=("failed to dispatch Build catalog on ${default_branch}")
fi

if [[ "${#post_merge_failures[@]}" -gt 0 ]]; then
  die "PR #${pr_number} was merged, but: $(printf '%s; ' "${post_merge_failures[@]}")a maintainer may need to run Build catalog manually"
fi
