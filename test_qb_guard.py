"""Exercise the session hold without a network, real accounts or Docker."""
import tempfile
import unittest
from unittest.mock import Mock, patch

import qb_guard
import qb_vpn as vpn


class GuardTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.guard = qb_guard.SessionGuard(directory.name)
        self.report = Mock()
        self.start = ('id', 'before', 'hotio')
        self.new = ('id', 'after', 'hotio')
        self.state = {'startup': False, 'state': False}
        self.events = []

        def control(cid, action):
            self.assertEqual(cid, 'id')
            if action in self.state:
                return self.state[action]
            self.events.append(action)
            if action == 'resume':
                self.state['state'] = False
            else:
                self.state['startup'] = action == 'true'

        def restart(settings, report, *, expected, prepare):
            self.assertEqual(expected, self.start)
            prepare()
            self.assertTrue(self.guard.marker.exists())
            self.events.append('restart')
            self.state['state'] = self.state['startup']
            self.ready.return_value = self.new

        self.control = self.enter_context(patch('qb_guard._control', side_effect=control))
        self.ready = self.enter_context(patch('qb_vpn.ready', return_value=self.start))
        self.restart = self.enter_context(patch('qb_vpn.restart', side_effect=restart))
        self.send = self.enter_context(patch('qb_vpn.send_cookie'))
        self.send.side_effect = lambda *a, **k: self.events.append('registered')

    def enter_context(self, context):
        value = context.start()
        self.addCleanup(context.stop)
        return value

    def test_release_order_and_owned_preferences(self):
        self.guard.restart({}, self.report)
        self.assertTrue(self.state['state'])
        self.guard.register({}, self.report)
        self.assertEqual(self.events, ['true', 'restart', 'registered', 'resume', 'false'])
        self.send.assert_called_once_with({}, expected=self.new)
        self.assertFalse(self.guard.marker.exists())

    def test_failure_survives_process_restart_and_retry(self):
        self.guard.restart({}, self.report)
        self.send.side_effect = vpn.VpnError('rate limited')
        with self.assertRaises(vpn.VpnError):
            self.guard.register({}, self.report)
        self.assertTrue(self.state['state'] and self.state['startup'])
        recovered = qb_guard.SessionGuard(self.guard.marker.parent)
        recovered.restart({}, self.report)
        self.restart.assert_called_once()
        self.send.side_effect = None
        recovered.register({}, self.report)
        self.assertFalse(self.state['state'] or self.state['startup'])

    def test_user_pause_is_never_claimed(self):
        for key in self.state:
            self.state[key] = True
            with self.assertRaises(vpn.VpnError):
                self.guard.restart({}, self.report)
            self.assertFalse(self.guard.marker.exists())
            self.state[key] = False
        self.restart.assert_not_called()

    def test_missing_startup_preference_stops_before_restart(self):
        self.control.side_effect = vpn.VpnError('unavailable')
        with self.assertRaises(vpn.VpnError):
            self.guard.restart({}, self.report)
        self.restart.assert_not_called()
        self.assertFalse(self.guard.marker.exists())

    def test_failed_arm_is_never_restarted(self):
        self.control.side_effect = None
        self.control.return_value = False
        with self.assertRaises(vpn.VpnError):
            self.guard.restart({}, self.report)
        self.assertEqual(self.events, [])

    def test_cannot_release_a_different_container(self):
        self.guard.restart({}, self.report)
        self.ready.return_value = ('other', 'after', 'hotio')
        with self.assertRaises(vpn.VpnError):
            self.guard.register({}, self.report)
        self.send.assert_not_called()
        self.assertTrue(self.state['state'])

    def test_unexpected_restart_during_registration(self):
        self.guard.restart({}, self.report)
        self.send.side_effect = lambda *a, **k: setattr(self.ready, 'return_value', ('id', 'later', 'hotio'))
        with self.assertRaises(vpn.VpnError):
            self.guard.register({}, self.report)
        self.assertTrue(self.state['state'])
        self.assertTrue(self.guard.marker.exists())

    def test_unmanaged_send_never_resumes(self):
        self.guard.register({}, self.report)
        self.send.assert_called_once_with({})
        self.control.assert_not_called()

    def test_user_release_before_registration_blocks_push(self):
        self.guard.restart({}, self.report)
        self.state['state'] = False
        with self.assertRaises(vpn.VpnError):
            self.guard.register({}, self.report)
        self.send.assert_not_called()


class LoopbackTest(unittest.TestCase):
    def test_no_push_for_substituted_target(self):
        with patch('qb_vpn.ready', return_value=('id', 'other', 'hotio')), \
             patch('qb_vpn._docker') as docker, self.assertRaises(vpn.VpnError):
            vpn.send_cookie({'qbittorrent_session_cookie': 'synthetic'},
                            expected=('id', 'new', 'hotio'))
        docker.assert_not_called()

    def test_only_boolean_flags_accepted(self):
        with patch('qb_vpn._docker') as docker:
            for value in ('', '0', 'null', 'forbidden', 'sensitive-placeholder'):
                docker.return_value = value
                with self.assertRaises(vpn.VpnError) as raised:
                    qb_guard._control('id', 'state')
                self.assertNotIn('sensitive-placeholder', str(raised.exception))
            docker.return_value = 'true\n'
            self.assertTrue(qb_guard._control('id', 'state'))
            self.assertEqual(docker.call_args.args[:2], ('exec', 'id'))
            self.assertIn('127.0.0.1', docker.call_args.args[4])
