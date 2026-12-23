#!/bin/sh
# An example for the setting "tell" that posts the text to a chat whose incoming webhook takes {"text": "..."} (Slack's does).
# Copy this file beside your cloud-week.json and write "tell": "sh tell-chat.sh" there.
# TELL_TO holds the webhook's address, on GitHub as a secret of that name. Whoever has the address can post, so it belongs in
# no file. The text holds speeds: take a private chat.
python3 -c 'import json, sys; print(json.dumps({"text": open(sys.argv[1], encoding="utf-8").read()}))' "$1" |
    curl -fsS -m 60 -H 'Content-Type: application/json' --data-binary @- "${TELL_TO:?no address}" > /dev/null
