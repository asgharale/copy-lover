#!/usr/bin/env bash
set -euo pipefail

cd /opt/copylover/repo/copylover
uv=/opt/copylover/runtime/uv/bin/uv
python=/opt/copylover/venv/bin/python
export UV_CACHE_DIR=/opt/copylover/runtime/cache
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1

"$uv" pip install --python "$python" --no-cache -r requirements.txt \
    -c deploy/native/redis6-constraints.txt "gunicorn>=23,<27"
runuser -u copylover -- "$python" manage.py check
runuser -u copylover -- "$python" manage.py migrate --noinput
runuser -u copylover -- "$python" manage.py collectstatic --noinput
runuser -u copylover -- "$python" manage.py setup_groups

install -m 0644 deploy/native/copylover-*.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable copylover-web copylover-worker copylover-public
systemctl restart copylover-web copylover-worker copylover-public
systemctl enable copylover-telegram
if [[ -f /opt/copylover/state/telegram.session ]]; then
    systemctl restart copylover-telegram
fi
for attempt in {1..15}; do
    if curl --silent --fail -H 'Host: balochat.ir' http://127.0.0.1:8092/admin/login/ >/dev/null \
        && runuser -u copylover -- /opt/copylover/venv/bin/celery -A config inspect ping --timeout=2 >/dev/null; then
        exit 0
    fi
    sleep 2
done
echo "Copylover web or worker health check failed." >&2
exit 1
