#!/bin/sh
# Copy beside cloud-week.json as alive.sh and set "alive": "sh alive.sh".
# Ask a service to alert you after two days without a visit to the address it gives you.
# Keep that address alone in ~/.edge-llm-bench-url, or set ALIVE_URL for the timer.
# A visit is enough. Nothing from the file in $1 goes to the service.
set -e
url=${ALIVE_URL:-$(cat "$HOME/.edge-llm-bench-url")}
exec curl -fsS --max-time 20 -o /dev/null -- "${url:?no address}"
