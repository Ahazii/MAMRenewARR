import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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


if __name__ == '__main__':
    unittest.main()
