#!/usr/bin/env bash
# Publish the read-only site to Heroku (see "Sharing the site" in DETAILS.md).
#
#   scripts/publish_heroku.sh APP --password   set or change the login's password
#   scripts/publish_heroku.sh APP              build, then deploy the current data
set -euo pipefail

app="${1:?usage: scripts/publish_heroku.sh APP [--password]}"
shift
cd "$(dirname "$0")/.."

if ! command -v heroku >/dev/null; then
  echo "Install the Heroku CLI and run 'heroku login' first: https://devcenter.heroku.com/articles/heroku-cli" >&2
  exit 1
fi

if [ "${1:-}" = "--password" ]; then
  read -rsp "Password for the site (username: sacaa): " password; echo
  read -rsp "Again: " again; echo
  [ "$password" = "$again" ] || { echo "The passwords don't match." >&2; exit 1; }
  # Only the hash leaves this machine; --with keeps the plugin out of the project's environment.
  hash=$(printf '%s' "$password" | uv run --with datasette-auth-passwords==1.1.1 datasette hash-password --no-confirm)
  heroku config:set -a "$app" "SACAA_PASSWORD_HASH=$hash" >/dev/null
  echo "Password set for $app."
  exit 0
fi

if [ -z "$(heroku config:get -a "$app" SACAA_PASSWORD_HASH)" ]; then
  echo "$app has no password yet; run: scripts/publish_heroku.sh $app --password" >&2
  exit 1
fi

uv run python -m sacaa.build
rm -rf dist/heroku
uv run python -m sacaa.publish dist/heroku

# Heroku builds what's pushed to its git remote; this throwaway repo holds only the public folder.
cd dist/heroku
git init -q -b main
git add -A
git commit -q -m "Publish $(date '+%Y-%m-%d %H:%M')"
git push --force "https://git.heroku.com/$app.git" main
echo "Published: $(heroku apps:info -a "$app" --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["app"]["web_url"])')"
