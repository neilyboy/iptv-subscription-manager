# IPTV Subscription Manager

A self-hosted, mobile-friendly web app for tracking IPTV subscriptions you manage for friends and family.

It stores people, provider hosts, usernames, encrypted service passwords, connection counts, renewal links, notes, and expiration dates. A built-in scheduler sends customizable expiration reminders through [ntfy](https://ntfy.sh/), including self-hosted ntfy servers.

## Why ntfy?

ntfy is a good fit here because publishing a notification is a simple HTTP request. You can use your own server, private topics, access tokens, priority levels, click-through URLs, and the existing Android/iOS apps. A separate notifier service is not required.

## Features

- Modern responsive dark UI for desktop and mobile
- First-run admin password setup or `ADMIN_PASSWORD` environment variable
- Customer/person management
- Subscription management:
  - service name and provider
  - host or portal URL
  - username and encrypted password storage
  - connection count
  - start and expiry dates
  - cost, renewal URL, and notes
  - active/inactive state
- Xtream provider verification:
  - **Verify with provider** button in the service form queries the host's `player_api.php` and shows the real account status, expiry date, and max/active connections, with one click to apply them to the form
  - saving a service with host/username/password automatically re-verifies and warns when the entered expiry date or connection count does not match what the provider reports
- Dashboard with active services, total connections, expiring services, and overdue services
- Global reminder schedule such as `30,14,7,3,1,0`
- Optional per-service reminder overrides
- Daily background notification checks
- Manual notification run and ntfy test notification
- ntfy server URL, topic, access token, priority, and click-through app URL settings
- SQLite persistence in one Docker volume
- No personal data, provider details, customer data, server addresses, or notification topics included in this repository

## Quick start with Docker Compose

```bash
git clone https://github.com/neilyboy/iptv-subscription-manager.git
cd iptv-subscription-manager
docker compose up -d --build
```

Open `http://localhost:8010` on the Docker host. Compose binds localhost only by default; use a HTTPS reverse proxy for LAN or remote access instead of exposing the plain HTTP port.

On first launch, the app generates a one-time setup code. Retrieve it on the Docker host:

```bash
docker compose exec iptv-manager cat /data/setup_token
```

Enter that code and create an administrator password in the web UI. The setup code is deleted after successful setup. Then open **Settings** and configure:

1. **ntfy server URL** — for example `https://ntfy.example.com`
2. **ntfy topic** — use a long random topic, not an obvious guessable name
3. **ntfy access token** — optional, only if your topic/server requires one
4. **Reminder time** — local container time
5. **Reminder days** — comma-separated days before expiration
6. **Public app URL** — optional; notifications can open the app when tapped

Use **Send test** to verify delivery before adding real subscriptions.

## Phone setup

1. Install the ntfy app from your platform's app store or F-Droid.
2. Add your ntfy server URL if you are self-hosting ntfy.
3. Subscribe to the same topic configured in this app.
4. Send a test notification from the app's settings page.

## Running without Docker

Requires Python 3.11+.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Then open `http://localhost:8000`. The first-run setup code is written to `data/setup_token` unless `SETUP_TOKEN` is set. Bind beyond localhost only behind HTTPS.

## Configuration

Most runtime configuration is stored in SQLite and managed through the web UI.

Optional environment variables:

| Variable | Purpose |
| --- | --- |
| `DATA_DIR` | SQLite/encryption-key storage path. Defaults to `./data` locally or `/data` in Docker. |
| `ADMIN_PASSWORD` | Fixed admin password. If set, first-run UI password setup is disabled. |
| `SETUP_TOKEN` | Fixed one-time first-run setup code. If unset, a random code is generated in `data/setup_token` or `/data/setup_token`. |
| `DATA_KEY` | Fernet encryption key for stored service passwords. Generate one before first use if you want to back it up independently. |
| `COOKIE_SECURE` | Set to `true` when serving the app over HTTPS. |
| `TZ` | Time zone used by the container for daily reminder timing. |

Generate a `DATA_KEY`:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Keep the key secret. If it changes or is lost, previously encrypted service passwords cannot be decrypted.

## Reverse proxy and HTTPS

Put the app behind your preferred reverse proxy when accessing it away from home. Enable `COOKIE_SECURE=true` after HTTPS is working.

Example Caddy configuration:

```caddy
iptv.example.com {
    reverse_proxy 127.0.0.1:8010
}
```

Example nginx location block:

```nginx
location / {
    proxy_pass http://127.0.0.1:8010;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
}
```

## Data and backups

Docker Compose stores the database and generated encryption key in the `iptv-manager-data` volume. Back up that volume or the underlying `iptv-manager.db` and `.data_key` files together.

To inspect the volume path:

```bash
docker volume inspect iptv-subscription-manager_iptv-manager-data
```

Do not commit real backups, exports, customer data, credentials, provider hosts, or ntfy topics to git.

## Security notes

- The app is single-admin and protected by an HTTP-only session cookie; signing out invalidates existing sessions server-side.
- First-run setup requires a one-time local setup code so another network client cannot claim a fresh installation.
- The data directory, database, encryption key, and setup token are restricted to owner-only permissions on direct Linux installs.
- Service passwords are encrypted at rest with Fernet.
- ntfy access tokens are stored in the local SQLite settings table.
- The web UI reveals a service password only when explicitly copying or editing it.
- Use HTTPS when exposing the app outside a trusted LAN.
- Choose an unguessable ntfy topic even when no access token is required.
- This project intentionally does not scrape, probe, or validate IPTV provider streams.

## Development

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

The frontend is dependency-free HTML/CSS/JavaScript served by FastAPI from `app/static`.
