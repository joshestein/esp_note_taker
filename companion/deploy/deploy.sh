#!/bin/bash
# Deploys one commit of the Companion. The commit must already be on main.
#
# GitHub Actions can run only this script, through a forced command on its SSH
# key, and sends only the commit ID. The code comes from GitHub, so a stolen key
# cannot install anything that is not on main. The script runs as the deploy user
# and needs sudo only to restart the service. A deploy does not update this
# script, the systemd unit or the Caddyfile: install those by hand.
#
#   sudo install -m 755 deploy/deploy.sh /usr/local/bin/companion-deploy
set -euo pipefail
umask 022

APP=/opt/companion
URL=https://github.com/joshestein/esp_note_taker.git
REPO=$HOME/.companion.git
export PATH=/usr/local/bin:/usr/bin:/bin

commit=${SSH_ORIGINAL_COMMAND:-${1:-}}
if ! [[ $commit =~ ^[0-9a-f]{40}$ ]]; then
    echo "Expected a full commit ID." >&2
    exit 1
fi

exec 9>"$HOME/.companion-deploy.lock"
flock 9

[ -d "$REPO" ] || git init --quiet --bare "$REPO"
git -C "$REPO" fetch --quiet "$URL" main
if ! git -C "$REPO" merge-base --is-ancestor "$commit" FETCH_HEAD; then
    echo "Commit $commit is not on main." >&2
    exit 1
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/new" "$work/old"
git -C "$REPO" archive "$commit:companion" | tar -xf - -C "$work/new"
# A commit from before the Transcript page has neither folder.
mkdir -p "$work/new/templates" "$work/new/static"
mkdir -p "$APP/templates" "$APP/static"
cp -r "$APP"/*.py "$APP/requirements.txt" "$APP/templates" "$APP/static" "$work/old/"

healthy() {
    # The model loads before the port opens. A request without a token gets 401.
    for _ in $(seq 60); do
        [ "$(curl -s --max-time 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/transcripts)" = 401 ] && return 0
        sleep 2
    done
    return 1
}

activate() {
    rm -rf "$APP"/*.py "$APP/templates" "$APP/static" &&
        cp -r "$1"/*.py "$1/requirements.txt" "$1/templates" "$1/static" "$APP/" &&
        uv pip sync --no-config --quiet --python "$APP/.venv/bin/python" "$APP/requirements.txt" &&
        sudo -n /usr/bin/systemctl restart companion.service &&
        healthy
}

if activate "$work/new"; then
    echo "$commit" > "$APP/REVISION"
    echo "Deployed $commit."
    exit 0
fi
echo "Deploy failed. Restoring the previous release." >&2
if activate "$work/old"; then
    echo "Previous release restored." >&2
else
    echo "Restore failed. The Companion may be down." >&2
fi
exit 1
