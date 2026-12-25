#!/bin/sh
# Copy beside cloud-week.json as alive.sh and set "alive": "sh alive.sh".
# In your private GitHub repository, add still-alive.yml to .github/workflows/ on the default branch.
# Create a branch called alive and put an empty alive.txt at its top. Turn on email for failed Actions runs.
# Install the GitHub CLI and sign in with gh auth login on the computer that measures.
# Write the repository name (owner/name) alone in ~/.edge-llm-bench-repo, or set ALIVE_REPO for the timer.
set -eu
repo=${ALIVE_REPO:-$(cat "$HOME/.edge-llm-bench-repo")}
[ "$(gh api "repos/${repo:?no repository}" --jq .private)" = true ] || exit 1
file="repos/$repo/contents/alive.txt"
sha=$(gh api "$file?ref=alive" --jq .sha)
content=$(base64 < "$1")
exec gh api -X PUT "$file" -f branch=alive -f message=Heartbeat -f sha="$sha" -f content="$content" --silent
