"""Hold a Hotio session across a managed restart without changing torrent states."""
import json
import os
from pathlib import Path

import qb_vpn as vpn

RECOVERY = ('qBittorrent startup hold is pending. Check the VPN and MAM error, '
            'then run Fix MyAnonamouse to retry registration without restarting. '
            'Do not start individual torrents or use Resume All.')

# Only Docker's loopback inside the exact VPN container. Do not return the
# preferences or torrent list (which may contain credentials) to the caller.
_QUERY = r"""
set -eu
port=${WEBUI_PORTS%%/*}
case "$port" in ''|*[!0-9]*) exit 1;; esac
base=http://127.0.0.1:$port
call() {
    url=$base/api/v2/$1
    shift
    curl -q -fsS --noproxy '*' --connect-timeout 2 --max-time 8 \
        --referer "$base/" --header "Origin: $base" "$@" "$url"
}
case "$1" in
    state) call 'sync/maindata?rid=0' | jq -c '.server_state.session_state' ;;
    startup) call app/preferences | jq -c '.start_paused' ;;
    true|false) call app/setPreferences --data "json={\"start_paused\":$1}" ;;
    resume) call transfer/resumeSession --data '' ;;
    *) exit 1 ;;
esac
"""


def _control(cid, action):
    try:
        value = vpn._docker('exec', cid, 'sh', '-ec', _QUERY, 'qb-guard', action,
                            timeout=15).strip()
    except vpn.VpnError:
        raise vpn.VpnError('Could not verify qBittorrent session controls on container loopback.') from None
    if action in ('state', 'startup'):
        if value not in ('true', 'false'):
            raise vpn.VpnError('This qBittorrent Web API does not report the session pause state.')
        return value == 'true'
    if value:
        raise vpn.VpnError('Unexpected qBittorrent session control response.')


class SessionGuard:
    def __init__(self, data_dir):
        self.marker = Path(data_dir) / 'qb_startup_hold.json'

    def _claim(self, cid, started):
        # Never overwrite an existing hold. A truncated record fails closed.
        fd = os.open(self.marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w') as f:
            json.dump({'container': cid, 'before': started}, f)
            f.flush()
            os.fsync(f.fileno())

    def _verify(self, settings):
        try:
            record = json.loads(self.marker.read_bytes())
        except (ValueError, OSError):
            raise vpn.VpnError('Cannot verify the qBittorrent startup hold record.') from None
        current = vpn.ready(settings)
        cid, started, kind = current
        if (kind != 'hotio' or not isinstance(record, dict) or record.get('container') != cid
                or not record.get('before') or record['before'] == started):
            raise vpn.VpnError('Container or startup changed unexpectedly. Review the hold before retrying.')
        if not _control(cid, 'startup') or not _control(cid, 'state'):
            raise vpn.VpnError('Cannot confirm the session is held. Check session and startup pause settings.')
        return current

    def restart(self, settings, report):
        if self.marker.exists():
            self._verify(settings)
            report('Reusing the verified paused session for registration. No second restart.')
            return 'Verified the existing qBittorrent hold.'
        identity = vpn.ready(settings)
        cid, started, kind = identity
        if kind != 'hotio':
            return 'Successfully restarted ' + vpn.restart(settings, report)
        if _control(cid, 'startup') or _control(cid, 'state'):
            raise vpn.VpnError('Existing user pause detected. Left qBittorrent unchanged.')

        def arm():
            self._claim(cid, started)
            _control(cid, 'true')
            if not _control(cid, 'startup'):
                raise vpn.VpnError('Could not enable paused startup. Restart cancelled.')
            report('Verified paused startup before the qBittorrent restart.')

        vpn.restart(settings, report, expected=identity, prepare=arm)
        self._verify(settings)
        report('Verified the new session is paused pending MAM registration.')
        return 'qBittorrent started paused. Complete MAM registration to resume.'

    def register(self, settings, report):
        if not self.marker.exists():
            vpn.send_cookie(settings)
            return
        held = self._verify(settings)
        vpn.send_cookie(settings, expected=held)
        report('MAM confirmed registration while the session was held.')
        if self._verify(settings) != held:
            raise vpn.VpnError('Container restarted during registration. Session remains held.')
        cid = held[0]
        # Keep paused startup set until the running session is confirmed active.
        _control(cid, 'resume')
        if _control(cid, 'state') or vpn.ready(settings) != held:
            raise vpn.VpnError('Could not verify session release. Check qBittorrent before retrying.')
        _control(cid, 'false')
        if _control(cid, 'startup') or _control(cid, 'state') or vpn.ready(settings) != held:
            raise vpn.VpnError('Check qBittorrent session and startup pause settings after registration.')
        self.marker.unlink()
        report('Session resumed after registration and original startup preference restored.')
