"""qBittorrent VPN checks and the MAM dynamic seedbox request."""
from collections import deque
from datetime import datetime
from ipaddress import IPv4Address
from pathlib import Path
import json
import re
import subprocess

DEFAULT_CONTAINER = 'binhex-qbittorrentvpn'
DEFAULT_LOG = '/app/shared/qbittorrent-logs/qbittorrent.log'
ENDPOINT = 'https://t.myanonamouse.net/json/dynamicSeedbox.php'


class VpnError(RuntimeError):
    """A safe error message with no raw Docker output or credentials."""


def target(settings):
    name = settings.get('qbittorrentvpn_container', DEFAULT_CONTAINER)
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', name):
        raise VpnError('Set a valid qBittorrent container name in Config.')
    return name


def _docker(*args, stdin=None, timeout=10):
    try:
        result = subprocess.run(['docker', *args], input=stdin, capture_output=True,
                                text=True, timeout=timeout, errors='replace')
    except (OSError, subprocess.TimeoutExpired):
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


def send_cookie(settings):
    cookie = settings.get('qbittorrent_session_cookie')
    if not isinstance(cookie, str) or cookie == '0' or not cookie or any(ord(c) < 33 or ord(c) > 126 or c in '";,\\' for c in cookie):
        raise VpnError('Create a valid qBittorrent session cookie first.')
    cid, _, _ = ready(settings)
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
