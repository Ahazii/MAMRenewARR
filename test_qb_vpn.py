import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import qb_vpn as vpn


class TestVpn(unittest.TestCase):
    def setUp(self):
        self.settings = {'qbittorrentvpn_container': 'hotio-qbittorrent',
                         'qbittorrent_session_cookie': 'SYNTHETIC%2F_cookie+abc=='}
        self.state = '/hotio-qbittorrent abc123 true 2026-12-05T12:00:00.000000000Z'
        self.p = patch('qb_vpn._docker')
        self.cmd = self.p.start()
        self.addCleanup(self.p.stop)

    def test_rechecks_id_binds_wireguard_and_streams_cookie(self):
        self.cmd.side_effect = [self.state, 'hotio', '{"Success":true}']
        vpn.send_cookie(self.settings)
        self.assertEqual(self.cmd.call_args_list[0].args[-1], 'hotio-qbittorrent')
        args, kw = self.cmd.call_args
        self.assertEqual(args[:4], ('exec', '-i', 'abc123', 'curl'))
        self.assertIn('if!wg0', args)
        self.assertIn('@-', args)
        self.assertNotIn('sudo', args)
        self.assertNotIn('SYNTHETIC', str(args))
        self.assertEqual(kw['stdin'], 'Cookie: mam_id=SYNTHETIC%2F_cookie+abc==\n')

    def test_rejects_mismatched_or_stopped_containers(self):
        for state in (self.state.replace('torrent ', 'torrent-other '), self.state.replace('true','false')):
            self.cmd.return_value = state
            with self.assertRaises(vpn.VpnError):
                vpn.send_cookie(self.settings)
        self.assertEqual(self.cmd.call_count, 2)

    def test_no_fallback_without_wireguard(self):
        self.cmd.side_effect = [self.state, vpn.VpnError('offline')]
        with self.assertRaises(vpn.VpnError):
            vpn.send_cookie(self.settings)
        self.assertEqual(self.cmd.call_count, 2)

    def test_rejects_invalid_cookie_and_name(self):
        for k, v in [('qbittorrent_session_cookie', 'test\nAnother: header'),
                     ('qbittorrent_session_cookie', '0'), ('qbittorrentvpn_container','--privileged')]:
            with self.assertRaises(vpn.VpnError):
                vpn.send_cookie(dict(self.settings, **{k: v}))
        self.cmd.assert_not_called()

    def test_no_raw_response_or_retry(self):
        for reply in ['{"Success":false,"msg":"Last change too recent"}', 'SYNTHETIC', '{"msg":"SYNTHETIC"}', '{"Success":"true"}']:
            self.cmd.side_effect = [self.state, 'hotio', reply]
            with self.assertRaises(vpn.VpnError) as error:
                vpn.send_cookie(self.settings)
            self.assertNotIn('SYNTHETIC', str(error.exception))
        self.assertEqual(self.cmd.call_count, 12)

    def test_current_hotio_logs_only(self):
        self.cmd.side_effect = [self.state, 'hotio', '[2026-12-05 12:00:05] [INF] [VPN] [IPV4] [PING: 3 ms] [NL] [ISP] [8.8.8.8].\npeer 1.1.1.1']
        self.assertEqual(vpn.vpn_address(self.settings), '8.8.8.8')
        self.assertIn(self.state.split()[-1], self.cmd.call_args.args)
        self.cmd.side_effect = [self.state, 'hotio', 'peer 1.1.1.1']
        with self.assertRaises(vpn.VpnError):
            vpn.vpn_address(self.settings)

    def test_binhex_ignores_stale_and_private_log_entries(self):
        self.assertEqual(vpn.target({}), 'binhex-qbittorrentvpn')
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'q.log'
            self.settings['qbittorrentvpn_logpath'] = str(path)
            for stamp, ip, ok in [('2018-01-01','8.8.8.8',False), ('2026-12-07','10.0.0.1',False),
                                  ('2026-12-07','8.8.8.8',True)]:
                path.write_text(f'(I) {stamp}T13:00:00 - Detected external IP. IP: "{ip}"\n')
                self.cmd.side_effect = [self.state, 'binhex']
                if ok:
                    self.assertEqual(vpn.vpn_address(self.settings), ip)
                else:
                    with self.assertRaises(vpn.VpnError):
                        vpn.vpn_address(self.settings)

    def test_timeout_and_nonzero_exit_are_sanitised(self):
        self.p.stop()
        with patch('qb_vpn.subprocess.run', side_effect=[subprocess.TimeoutExpired('SYNTHETIC', 2),
                  subprocess.CompletedProcess([], 1, '', 'SYNTHETIC')]):
            for _ in range(2):
                with self.assertRaises(vpn.VpnError) as error:
                    vpn.ready(self.settings)
                self.assertNotIn('SYNTHETIC', str(error.exception))


class TestRestart(unittest.TestCase):
    def setUp(self):
        self.settings = {'qbittorrentvpn_container': 'hotio-qbittorrent',
                         'qbittorrent_url': 'http://localhost:8080', 'qbittorrent_restart_delay': '120'}
        self.before = '/hotio-qbittorrent abc123 old 180'
        self.after = ('abc123', 'new', 'hotio')
        self.now = 0
        self.report = Mock()
        for attr in ('_docker', 'ready', 'requests.get', 'time.sleep', 'time.monotonic'):
            p = patch('qb_vpn.' + attr)
            setattr(self, attr.split('.')[-1], p.start())
            self.addCleanup(p.stop)
        self.monotonic.side_effect = lambda: self.now
        self.sleep.side_effect = self.advance
        self.get.return_value.status_code = 200
        self.ready.return_value = self.after
        self._docker.side_effect = [self.before, 'abc123']

    def advance(self, seconds):
        self.now += seconds

    def restart(self):
        return vpn.restart(self.settings, self.report)

    def test_slow_shutdown_does_not_consume_readiness_time(self):
        def docker(command, *args, **kwargs):
            if command == 'inspect':
                return self.before
            self.assertEqual((command, args, kwargs), ('restart', ('abc123',), {'timeout': 210}))
            self.advance(113)
        self._docker.side_effect = docker
        self.get.side_effect = [vpn.requests.ConnectionError()] * 10 + [Mock(status_code=200)] * 2
        self.ready.side_effect = [vpn.VpnError('VPN starting'), self.after]
        self.assertEqual(self.restart(), 'hotio-qbittorrent')
        self.assertEqual(self.now, 135)
        self.assertEqual(self._docker.call_count, 2)

    def test_pending_restart_waits_for_new_start_and_never_reissues(self):
        self._docker.side_effect = [self.before, vpn.DockerTimeout('pending')]
        self.ready.side_effect = [('abc123', 'old', 'hotio'), self.after]
        self.assertEqual(self.restart(), 'hotio-qbittorrent')
        self.assertEqual(self.ready.call_count, 2)
        self.assertEqual(self._docker.call_args_list[1:], [call('restart', 'abc123', timeout=210)])

    def test_old_start_replacement_and_unready_vpn_fail_closed(self):
        for result in [('abc123', 'old', 'hotio'), ('other', 'new', 'hotio'), vpn.VpnError('starting')]:
            self._docker.reset_mock()
            self._docker.side_effect = [self.before, 'abc123']
            self.ready.side_effect = [result] * 60
            with self.assertRaisesRegex(vpn.VpnError, 'No second restart'):
                self.restart()
            self.assertEqual(self._docker.call_count, 2)

    def test_rejects_wrong_target_and_failed_command(self):
        self._docker.side_effect = [self.before.replace('hotio-', 'wrong-')]
        with self.assertRaises(vpn.VpnError):
            self.restart()
        self.assertEqual(self._docker.call_count, 1)
        self._docker.side_effect = [self.before, vpn.VpnError('SYNTHETIC')]
        with self.assertRaises(vpn.VpnError) as exc:
            self.restart()
        self.assertNotIn('SYNTHETIC', str(exc.exception))
        self.get.assert_not_called()

    def test_invalid_configuration_and_concurrent_restart_do_not_touch_docker(self):
        with vpn._restart_lock, self.assertRaisesRegex(vpn.VpnError, 'already'):
            self.restart()
        for key, val in [('qbittorrent_restart_delay', '0'), ('qbittorrent_url', 'file:///tmp')]:
            with patch.dict(self.settings, {key: val}), self.assertRaises(vpn.VpnError):
                self.restart()
        self._docker.assert_not_called()

    def test_missing_stop_timeout_and_delayed_web_ui(self):
        self._docker.side_effect = [self.before.replace('180', 'null'), 'abc123']
        self.get.side_effect = [Mock(status_code=503), Mock(status_code=403)]
        self.restart()
        self._docker.assert_called_with('restart', 'abc123', timeout=210)
        self.ready.assert_called_once()


if __name__ == '__main__':
    unittest.main()
