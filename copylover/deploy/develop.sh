#!/usr/bin/env bash
set -euo pipefail

root="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
cd "$root"
exec 9>.git/copylover-deploy.lock
flock -n 9

if [[ "$(git branch --show-current)" != develop || -n "$(git status --porcelain)" ]]; then
    echo "Deployment requires a clean checkout of develop." >&2
    exit 1
fi

git fetch origin develop
git merge-base --is-ancestor HEAD origin/develop
git merge --ff-only origin/develop
cd copylover

if [[ ! -s .env ]]; then
    echo "Create copylover/.env on the server first." >&2
    exit 1
fi

if [[ "$root" == /opt/copylover/repo && -x /opt/copylover/venv/bin/python ]]; then
    bash deploy/native/update.sh
    exit
fi

docker compose --parallel 1 up -d --build --wait --wait-timeout 240
endpoint="$(docker compose port proxy 8080)"
curl --fail --silent --show-error --retry 5 --retry-connrefused "http://$endpoint/admin/login/" >/dev/null
git log -1 --oneline
