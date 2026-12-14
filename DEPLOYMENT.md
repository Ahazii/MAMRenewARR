# Deployment Guide

## Requirements

- Docker with socket access: `/var/run/docker.sock` (for container communication)
- A running Binhex or Hotio qBittorrent container with WireGuard on `wg0`.
- Port 5000 available (or custom via `PORT` env var)

## Hotio qBittorrent

### Hotio renewal hold

The timer, Fix All, Fix MyAnonamouse and the advanced restart use qBittorrent's session pause on Hotio. The Web API must support `start_paused`, `session_state` and `transfer/resumeSession`. Tested with qBittorrent 5.3.1. The container needs curl, jq and working loopback API access on its configured Web UI port. Keep remote authentication and WireGuard enabled. If the session is already paused or configured to start paused, the renewal stops before taking ownership.

MAMRenewARR records the container ID and previous start in `/app/data/qb_startup_hold.json` before arming paused startup. It checks the replacement session and VPN, registers the seedbox and releases the session only after MAM confirms success. This preserves per-torrent stop and force flags. Unmanaged restarts outside MAMRenewARR retain normal startup behaviour.

If the hold remains after an error, check the logs, VPN status, MAM policy prompts and any retry delay. Use **Fix MyAnonamouse** to retry on the same held instance. In Advanced mode, complete the qBittorrent session creation and send the cookie to MAM. Prowlarr alone cannot release the hold. Avoid Resume All.

If the container was replaced or the record cannot be verified, check the active container, its pause flags and MAM registration manually. Keep transfers paused until the current VPN address is confirmed. Once verified, resume the session, restore the original startup preference and archive the stale record before running another renewal.

### VPN configuration

In Config, enter the exact container name (for example `hotio-qbittorrent`), its web URL and the readiness wait (default 120 seconds). Bind qBittorrent to `wg0`. Enable Hotio VPN and automatic port forwarding for PIA. If using the example mounts below, replace the source of the read-only log mount with the new profile's `data/logs` folder. Preserve the target `/app/shared/qbittorrent-logs`.

MAMRenewARR allows Docker its configured stop timeout plus 30 seconds, with a minimum of 60 seconds. Without a finite stop timeout it waits at least 210 seconds. The readiness wait starts separately. A delayed Docker response never triggers a second stop or restart. The app checks the same container ID, a changed start time, the Web UI and the VPN before clearing sessions. If verification fails, check Docker and VPN logs before trying again.

Login and renewal both check the running container, process, recent WireGuard handshake, route and listener. Hotio must have a default-drop output firewall and the validated forwarded port must match the listener when automatic forwarding is enabled. Hotio's IPv4 report must belong to this container start. Binhex uses a current, explicit qBittorrent external address log entry. An unavailable VPN address stops session creation.

The seedbox update runs curl directly inside the verified container, bound to wg0. It sends the cookie via standard input. Keep the app and Docker socket private. The existing Advanced screen and settings store still contain credentials. Do not publish the app to the internet.

Run `python -m unittest -v test_qb_vpn` for synthetic checks without a tracker connection.

---

## Unraid Template (Recommended)

### Method 1: Community Applications (Coming Soon)
1. Go to **Apps** tab in Unraid
2. Search for `MAMRenewARR`
3. Click **Install**

### Method 2: Manual Template
1. Go to **Docker** tab → **Add Container**
2. Under **Template repositories**, add:
   ```
   https://raw.githubusercontent.com/Ahazii/MAMRenewARR/main/mamrenewarr.xml
   ```
3. Select **MAMRenewARR** from template dropdown
4. Configure settings:
   - **WebUI Port**: 5000 (or custom)
   - **Data Path**: `/mnt/user/appdata/MAMRenewARR`
   - **Timezone**: Your timezone (e.g. `Europe/London`)
5. Click **Apply**

**Access**: `http://YOUR-UNRAID-IP:5000`

---

## Manual Docker Installation

### Using GitHub Container Registry (GHCR)

```bash
docker run -d --name mamrenewarr \
  -p 5000:5000 \
  -e TZ=Europe/London \
  -e PORT=5000 \
  -v /mnt/user/appdata/MAMRenewARR:/app/data \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v /mnt/user/appdata/binhex-qbittorrentvpn/qBittorrent/data/logs:/app/shared/qbittorrent-logs:ro \
  -v /etc/localtime:/etc/localtime:ro \
  --restart unless-stopped \
  ghcr.io/ahazii/mamrenewarr:main
```

### Building from Source

```bash
cd /mnt/user/appdata
git clone https://github.com/Ahazii/MAMRenewARR
cd MAMRenewARR
docker build -t mamrenewarr:latest .
docker run -d --name mamrenewarr \
  -p 5000:5000 \
  -e TZ=Europe/London \
  -e PORT=5000 \
  -v /mnt/user/appdata/MAMRenewARR:/app/data \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v /mnt/user/appdata/binhex-qbittorrentvpn/qBittorrent/data/logs:/app/shared/qbittorrent-logs:ro \
  -v /etc/localtime:/etc/localtime:ro \
  --restart unless-stopped \
  mamrenewarr:latest
```

---

## Updates

### Unraid Template
1. Go to **Docker** tab
2. Click **Check for Updates**
3. Click **Update** if available

### Manual (GHCR)
```bash
docker pull ghcr.io/ahazii/mamrenewarr:main
docker stop mamrenewarr && docker rm mamrenewarr
docker run -d --name mamrenewarr \
  -p 5000:5000 \
  -e TZ=Europe/London \
  -e PORT=5000 \
  -v /mnt/user/appdata/MAMRenewARR:/app/data \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v /mnt/user/appdata/binhex-qbittorrentvpn/qBittorrent/data/logs:/app/shared/qbittorrent-logs:ro \
  -v /etc/localtime:/etc/localtime:ro \
  --restart unless-stopped \
  ghcr.io/ahazii/mamrenewarr:main
```

### From Source
```bash
cd /mnt/user/appdata/MAMRenewARR
git pull origin main
docker build -t mamrenewarr:latest .
docker stop mamrenewarr && docker rm mamrenewarr
docker run -d --name mamrenewarr \
  -p 5000:5000 \
  -e TZ=Europe/London \
  -e PORT=5000 \
  -v /mnt/user/appdata/MAMRenewARR:/app/data \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v /mnt/user/appdata/binhex-qbittorrentvpn/qBittorrent/data/logs:/app/shared/qbittorrent-logs:ro \
  -v /etc/localtime:/etc/localtime:ro \
  --restart unless-stopped \
  mamrenewarr:latest
```

---

## Timezone Configuration

Replace `Europe/London` in the docker run command with your timezone:

| Region | Timezone | DST Handling |
|--------|----------|-------------|
| **UK** | `Europe/London` | ✅ Auto (BST) |
| **France** | `Europe/Paris` | ✅ Auto (CEST) |
| **Germany** | `Europe/Berlin` | ✅ Auto (CEST) |
| **Spain** | `Europe/Madrid` | ✅ Auto (CEST) |
| **Italy** | `Europe/Rome` | ✅ Auto (CEST) |
| **Netherlands** | `Europe/Amsterdam` | ✅ Auto (CEST) |
| **Belgium** | `Europe/Brussels` | ✅ Auto (CEST) |
| **Poland** | `Europe/Warsaw` | ✅ Auto (CEST) |
| **Sweden** | `Europe/Stockholm` | ✅ Auto (CEST) |
| **Norway** | `Europe/Oslo` | ✅ Auto (CEST) |
| US East | `America/New_York` | ✅ Auto |
| US West | `America/Los_Angeles` | ✅ Auto |
| Asia | `Asia/Tokyo` | No DST |

**Note**: All timezones automatically handle Daylight Saving Time (DST) transitions.

---

## Volume Mounts Explained

The docker run command includes several volume mounts:

| Mount | Purpose |
|-------|--------|
| `/var/run/docker.sock` | **Docker Socket** - Allows container to restart qBittorrent/Prowlarr containers |
| `/etc/localtime` | **System Time** - Syncs container time with host timezone |
| `/app/data` | **Persistent Storage** - Saves settings, cookies, and run history |
| `/app/shared/qbittorrent-logs` | **VPN IP Detection** - Reads qBittorrent logs to detect VPN IP |

**Important**: The Docker socket mount (`/var/run/docker.sock`) is required for the container restart functionality in Advanced Mode.

---

## Troubleshooting

**Container won't start:**
```bash
docker logs mamrenewarr
```

**Check if running:**
```bash
docker ps | grep mamrenewarr
```

**Restart container:**
```bash
docker restart mamrenewarr
```

**View settings:**
```bash
cat /mnt/user/appdata/MAMRenewARR/settings.json
```

**View logs:**
```bash
cat /mnt/user/appdata/MAMRenewARR/mamrenewarr.log
```
Or use the web interface: `http://YOUR-IP:5000/logs`

---

## Port Configuration

To use a custom port (e.g., 8080 instead of 5000):

```bash
-p 8080:8080 -e PORT=8080
```

**Unraid**: Change "WebUI Port" and "Application Port" in template settings.

---

## GitHub Actions Auto-Build

The repository includes a GitHub Actions workflow that automatically builds and pushes images to GHCR on every push to `main`.

**Important**: Ensure the GHCR package is set to **Public**:
1. Go to: https://github.com/users/Ahazii/packages/container/mamrenewarr/settings
2. Scroll to "Danger Zone" → "Change visibility"
3. Set to **Public**
