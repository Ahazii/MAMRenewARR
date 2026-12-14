"""qBittorrent VPN checks and the MAM dynamic seedbox request."""
from collections import deque
from datetime import datetime
from ipaddress import IPv4Address
from pathlib import Path
import json
import re
import subprocess
import threading
import time

import requests

DEFAULT_CONTAINER = 'binhex-qbittorrentvpn'
DEFAULT_LOG = '/app/shared/qbittorrent-logs/qbittorrent.log'
ENDPOINT = 'https://t.myanonamouse.net/json/dynamicSeedbox.php'


class VpnError(RuntimeError):
    """A safe error message with no raw Docker output or credentials."""


class DockerTimeout(VpnError):
    """The Docker daemon may still be processing a timed-out command."""


_restart_lock = threading.Lock()


def target(settings):
    name = settings.get('qbittorrentvpn_container', DEFAULT_CONTAINER)
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', name):
        raise VpnError('Set a valid qBittorrent container name in Config.')
    return name


def _docker(*args, stdin=None, timeout=10):
    try:
        result = subprocess.run(['docker', *args], input=stdin, capture_output=True,
                                text=True, timeout=timeout, errors='replace')
    except subprocess.TimeoutExpired:
        raise DockerTimeout('Docker command timed out.') from None
    except OSError:
        raise VpnError('Docker unavailable or timed out. Check the configured container.') from None
    if result.returncode:
        raise VpnError('Docker or VPN check failed. Verify the target, wg0 and the qBittorrent listener.')
    return result.stdout


# Fixed shell text. No request values or cookies are interpolated here.
_PROBE = r'''
set -eu
command -v curl >/dev/null
pidof qbittorrent-nox-lib2 >/dev/null || pidof qbittorrent-nox-lib1 >/dev/null || pidof qbittorrent-nox >/dev/null
last=$(wg show wg0 latest-handshakes | awk 'NR==1 {print $2}')
age=$(($(date +%s)-last))
test "$last" -gt 0 && test "$age" -ge 0 && test "$age" -le 180 || exit 1
ip -4 route get 1.1.1.1 | grep -q 'dev wg0 '
listeners=$(ss -Hlnt | awk '$4 ~ /%wg0:[0-9]+$/ {print $4}')
test -n "$listeners"
if [ -d /etc/s6-overlay/s6-rc.d/service-qbittorrent ]; then
    nft list chain inet hotio output | grep -q 'policy drop'
    if [ "$VPN_AUTO_PORT_FORWARD" = true ]; then
        port=$(head -n1 /config/wireguard/forwarded_port_validated)
        test "$port" -gt 0
        echo "$listeners" | grep -qF "%wg0:$port" && echo "$listeners" | cut -d: -f2 | grep -qxF "$port" || exit 1
    fi
    echo hotio
else
    echo binhex
fi
'''


def ready(settings):
    name = target(settings)
    state = _docker('inspect', '--type=container', '--format',
                    '{{.Name}} {{.Id}} {{.State.Running}} {{.State.StartedAt}}', name).split()
    if len(state) != 4 or state[0] != '/' + name or state[2] != 'true':
        raise VpnError('The exact configured qBittorrent container is not running.')
    # Pin the exec to the inspected ID so a renamed/replaced container cannot receive the cookie.
    kind = _docker('exec', state[1], 'sh', '-ec', _PROBE).strip()
    if kind not in ('hotio', 'binhex'):
        raise VpnError('Could not verify qBittorrent and WireGuard.')
    return state[1], state[3], kind


def restart(settings, report, *, expected=None, prepare=None):
    """Issue one restart, then verify the new start of that exact container."""
    if not _restart_lock.acquire(blocking=False):
        raise VpnError('A qBittorrent restart is already in progress.')
    try:
        name = target(settings)
        url = settings.get('qbittorrent_url', '').strip()
        if not url:
            raise VpnError('Set the qBittorrent Web UI URL in Config first.')
        if '://' not in url:
            url = 'http://' + url
        try:
            requests.Request('GET', url).prepare()
            if not url.startswith(('http://', 'https://')):
                raise ValueError
            delay = int(settings.get('qbittorrent_restart_delay', 120))
            if not 30 <= delay <= 600:
                raise ValueError
        except (ValueError, TypeError, requests.RequestException):
            raise VpnError('Check the Web UI URL and readiness wait in Config.') from None

        # Docker keeps processing a restart when its CLI times out. Do not
        # interrupt a graceful shutdown or send a second stop/start command.
        state = _docker('inspect', '--type=container', '--format',
                        '{{.Name}} {{.Id}} {{.State.StartedAt}} {{json .Config.StopTimeout}}',
                        name).split()
        if len(state) != 4 or state[0] != '/' + name:
            raise VpnError('Could not identify the configured qBittorrent container.')
        _, cid, previous, grace = state
        if expected is not None and (cid, previous) != expected[:2]:
            raise VpnError('Container changed before restart. No restart was sent.')
        command_wait = max(60, int(grace) + 30) if grace.isdigit() else max(210, delay)
        if prepare is not None:
            prepare()
        report(f'Waiting up to {command_wait}s for Docker to restart {name}.')
        started = time.monotonic()
        try:
            _docker('restart', cid, timeout=command_wait)
        except DockerTimeout:
            report('Docker is still pending. Checking for a new start without retrying.')
        except VpnError:
            raise VpnError('Docker could not restart qBittorrent. Check the container logs.') from None

        report(f'Allowing {delay}s for the new Web UI, WireGuard and listening port.')
        deadline = time.monotonic() + delay
        while time.monotonic() < deadline:
            try:
                response = requests.get(url, timeout=5, allow_redirects=False)
                if response.status_code in (200, 401, 403):
                    actual, stamp, _ = ready(settings)
                    if actual == cid and stamp != previous:
                        report(f'New start and VPN verified after {int(time.monotonic() - started)}s.')
                        return name
            except (requests.RequestException, VpnError):
                pass
            time.sleep(2)
        raise VpnError('Could not confirm a new qBittorrent start, Web UI and VPN. '
                       'No second restart was sent. Check Docker and the VPN logs.')
    finally:
        _restart_lock.release()


def _public(value):
    try:
        ip = IPv4Address(value)
        if ip.is_global and not ip.is_multicast:
            return str(ip)
    except ValueError:
        pass
    raise VpnError('No confirmed public VPN IPv4 address for this container start.')


def vpn_address(settings):
    cid, started, kind = ready(settings)
    if kind == 'hotio':
        # Only Hotio's own startup report, never a peer address or the host's public IP.
        output = _docker('logs', '--since', started, '--tail', '2000', cid)
        for line in reversed(output.splitlines()):
            match = re.search(r'\[INF\] \[VPN\] \[IPV4\] \[PING:[^\n]*\[([\d.]+)\]\.\s*$', line)
            if match:
                return _public(match[1])
    else:
        try:
            since = datetime.fromisoformat(started.replace('Z', '+00:00')).timestamp()
            with Path(settings.get('qbittorrentvpn_logpath', DEFAULT_LOG)).open(errors='replace') as f:
                lines = deque(f, maxlen=4000)
            for line in reversed(lines):
                match = re.match(r'^\(I\) ([\dT:.-]+) - Detected external IP\. IP: "?([\d.]+)"?', line)
                if match and datetime.fromisoformat(match[1]).timestamp() >= int(since):
                    return _public(match[2])
        except (OSError, ValueError):
            pass
    raise VpnError('No current VPN address in the container logs. Check the VPN before renewing.')


def send_cookie(settings, *, expected=None):
    cookie = settings.get('qbittorrent_session_cookie')
    if not isinstance(cookie, str) or cookie == '0' or not cookie or any(ord(c) < 33 or ord(c) > 126 or c in '";,\\' for c in cookie):
        raise VpnError('Create a valid qBittorrent session cookie first.')
    current = ready(settings)
    if expected is not None and current != expected:
        raise VpnError('Container changed before registration. Session remains held.')
    cid = current[0]
    # No shell, redirects, proxy, cookie file, command-line secrets or host fallback.
    raw = _docker('exec', '-i', cid, 'curl', '-q', '-4', '--silent', '--noproxy', '*',
                  '--interface', 'if!wg0', '--connect-timeout', '8', '--max-time', '25',
                  '--header', '@-', ENDPOINT, stdin='Cookie: mam_id=' + cookie + '\n', timeout=30)
    try:
        reply = json.loads(raw)
    except ValueError:
        raise VpnError('MAM returned an unreadable response. Check the session before retrying.') from None
    if isinstance(reply, dict) and reply.get('Success') is True:
        return
    if isinstance(reply, dict) and reply.get('msg') == 'Last change too recent':
        raise VpnError('MAM rate limit: Last change too recent. Wait before retrying.')
    raise VpnError('MAM did not accept the seedbox update. Check the session and account limits.')
