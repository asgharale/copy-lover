# Deploy on a small Linux server

## Existing PostgreSQL, Redis and Nginx

For a server already hosting other services, the native deployment in `deploy/native/` uses one Gunicorn worker, a single-slot Celery worker with its scheduler, and a combined Bale/Eitaa public watcher. It does not create database, Redis or proxy containers. PostgreSQL must have the vector extension installed, and Copylover should have its own database and user. Reserve an unused Redis database number.

The native layout on the current server uses `/opt/copylover/repo`, an isolated Python virtual environment at `/opt/copylover/venv`, and the URL prefix `/copylover`. The app listens only on `127.0.0.1:8092`. Set `DJANGO_SCRIPT_PREFIX=/copylover`, `PUBLIC_BASE_URL=https://balochat.ir` (without the prefix), and `DJANGO_SECURE_COOKIES=1` in the server's private `.env`. Include `deploy/native/nginx-copylover.conf` inside the existing Nginx virtual host, after installing it as an Nginx snippet. Keep the existing application locations.

Native updates are handled by `deploy/native/update.sh` through the same `develop` deployment workflow; the server checkout must remain on `develop`. Run the updater as root from the deployment script. The Telegram account watcher is enabled once a session is configured; the Bale and Eitaa watcher starts automatically.

Inspect the native deployment with:

```sh
systemctl status copylover-web copylover-worker copylover-public
journalctl -u copylover-worker -n 50 --no-pager
cd /opt/copylover/repo/copylover
runuser -u copylover -- /opt/copylover/venv/bin/python manage.py check
```

The direct bot webhook endpoints use the mounted URL prefix. Register them from Django admin or the existing control webhook command after configuring their tokens. Keep the existing server Nginx configuration and database credentials private.

Run the commands below from the directory containing `docker-compose.yml` on the Linux server. Use Docker Engine with the Compose plugin.

## Prepare Ubuntu

For a new Ubuntu server, install Docker using its official apt repository. Follow Docker’s upgrade instructions if the server already has Docker packages installed. [Docker for Ubuntu](https://docs.docker.com/engine/install/ubuntu/)

```sh
sudo apt-get update
sudo apt-get install -y ca-certificates curl git
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
codename="$(. /etc/os-release && printf '%s' "${UBUNTU_CODENAME:-$VERSION_CODENAME}")"
sudo tee /etc/apt/sources.list.d/docker.sources >/dev/null <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $codename
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"
```

Reconnect over SSH to apply group membership. The Docker group grants privileges comparable to root, so use a trusted deployment account.

```sh
docker compose version
mkdir -p "$HOME/apps"
git clone --branch develop https://github.com/asgharale/copy-lover.git "$HOME/apps/copy-lover"
cd "$HOME/apps/copy-lover/copylover"
umask 077
touch .env
chmod 600 .env
nano .env
```

## Configure and start

Fill in the private `.env` file with these settings. Generate fresh values for a new installation. Run `openssl rand -hex 32` separately for `SECRET_KEY` and `DB_PASSWORD`.

```dotenv
SECRET_KEY=replace_with_a_long_random_value
FERNET_KEY=replace_with_a_fernet_key
DB_PASSWORD=replace_with_a_database_password
ALLOWED_HOSTS=copy.example.com
PUBLIC_BASE_URL=https://copy.example.com
DJANGO_SECURE_COOKIES=1
```

For `FERNET_KEY`, run `openssl rand 32 | openssl base64 -A | tr '+/' '-_'`. Keep the same key for the lifetime of the database because it encrypts saved bot tokens. For an existing Compose database, use its existing database credentials. Changing the environment alone does not change the password inside an initialized volume.

```sh
docker compose --parallel 1 up -d --build
docker compose ps -a
docker compose logs setup
docker compose exec web python manage.py setup_groups
docker compose exec web python manage.py bootstrap_admin
```

Run the last two commands when setting up a new installation. The default login is `admin`. The command prompts for your password and validates it. Add `--phone 09121234567` with your own number if you want to link the account to a control bot. The setup service runs migrations and collects Django admin static files before the app starts. PostgreSQL, Redis, media, the reader session, and Celery Beat state use named volumes.

The app listens on the server’s `127.0.0.1:8000`. Point a host HTTPS reverse proxy at that address and forward the original `Host` header. Set `X-Forwarded-Proto` to `https` on TLS requests and overwrite any incoming value. Set `APP_PORT` in `.env` if port 8000 is in use. For local HTTP testing on the server, use `localhost` and omit `DJANGO_SECURE_COOKIES`.

For example, after pointing your domain at the server and opening ports 80 and 443, install Nginx and Certbot. Replace `copy.example.com` with the domain in `.env`.

```sh
sudo apt-get install -y nginx certbot python3-certbot-nginx
sudo tee /etc/nginx/sites-available/copylover >/dev/null <<'NGINX'
server {
    listen 80;
    server_name copy.example.com;
    client_max_body_size 16m;
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
NGINX
sudo ln -s /etc/nginx/sites-available/copylover /etc/nginx/sites-enabled/copylover
sudo nginx -t
sudo systemctl reload nginx
sudo certbot --nginx -d copy.example.com
```

Open `https://copy.example.com/admin/` after TLS is active.

## Watchers and bots

The Telegram, Bale, and Eitaa public watchers start by default. They use the existing opt-in and publication cutoff for each source. To use the Telegram account reader, set its API credentials in `.env` and sign in once on the server. [Public channel setup](PUBLIC_CHANNELS.md)

```sh
docker compose run --rm watch-telegram python manage.py watch_telegram_channels --login
```

For direct and control bots, configure webhooks through the admin and `docker compose exec web python manage.py set_control_webhooks`. Set the control bot tokens and `CONTROL_WEBHOOK_SECRET` in `.env` before registering control webhooks.

If you prefer bot polling, start the corresponding poller after adding the bots. Polling switches those bots away from webhook delivery.

```sh
docker compose --profile polling up -d
```

## Resource budget

The default services have a combined steady-state memory ceiling of about 1.52 GiB. The optional bot pollers add 224 MiB. The setup service exits before the web server and workers start. Celery processes one task at a time, Gunicorn uses one worker, and the default embedding backend is `hash`. Remote embeddings are an option when configured. Album uploads use temporary disk files. Leave room on the worker’s disk for the largest album and keep its temporary directory off tmpfs on a small VPS. Logo processing still needs memory for one decoded photo at a time. Use `docker stats` and the Compose logs to check memory pressure.

## Deploy automatically on updates to develop

1. Complete the first deployment above. Keep the server checkout on `develop` and keep `copylover/.env` on the server.
2. From a trusted workstation, generate a dedicated key with `ssh-keygen -t ed25519 -f ~/.ssh/copylover-actions`. Install only its public key for the deployment user with `ssh-copy-id -i ~/.ssh/copylover-actions.pub deploy@your-server`. Use a key without a passphrase for this unattended workflow and store its private half only as a GitHub secret.
3. In the GitHub repository, create the `production` environment. In **Settings → Secrets and variables → Actions**, add the secrets and variables below. If you restrict deployment branches on the environment, allow `develop`.

| Kind | Name | Value |
|---|---|---|
| Secret | `DEPLOY_SSH_KEY` | Contents of the dedicated private key |
| Secret | `DEPLOY_KNOWN_HOSTS` | The trusted SSH host key entry for the same host and port, verified from the server console or an existing trusted connection |
| Variable | `DEPLOY_HOST` | Server DNS name or IPv4 address |
| Variable | `DEPLOY_USER` | Server deployment username |
| Variable | `DEPLOY_PORT` | SSH port. Defaults to `22` |
| Variable | `DEPLOY_PATH` | Absolute repository root, for example `/home/deploy/apps/copy-lover` |
| Variable | `DEPLOY_ENABLED` | Set to `true` when ready to deploy |

Use the **Actions → Deploy develop to Ubuntu** workflow to test the first deployment from `develop`. Each push to `develop`, including a GitHub PR merge into it, then starts a deployment. The server script fast-forwards its clean checkout, rebuilds and restarts Compose, and checks the admin login endpoint.

On the Iranian server, verify access to GitHub, Docker Hub, your Python package index, and the messaging platforms you enable. The GitHub-hosted runner also needs SSH access to the server. Keep the workflow disabled until those connections work.
