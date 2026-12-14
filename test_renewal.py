"""Regression tests. All account, network and Docker interactions are synthetic."""
import os
import tempfile
import unittest
from unittest.mock import patch, Mock
from contextlib import ExitStack

_tmp = tempfile.TemporaryDirectory()
with patch.dict(os.environ, MAMRENEWARR_DATA_DIR=_tmp.name):
    import app as service


class RenewalTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(service.app.test_request_context())
        self.saved = {
            'qbittorrent_session_cookie': 'synthetic-old-q',
            'prowlarr_session_cookie': 'synthetic-old-p',
        }
        stack.enter_context(patch.object(service, 'load_settings', side_effect=self.saved.copy))
        stack.enter_context(patch.object(service, 'save_settings', side_effect=self.saved.update))
        stack.enter_context(patch.object(service.time, 'sleep'))
        self.history = stack.enter_context(patch.object(service, 'save_run_to_history'))
        def result(ok=True):
            return service.jsonify(success=ok, message='synthetic test result',
                                   external_ip='192.0.2.5', vpn_ip='192.0.2.6')
        self.ok = result()
        self.fail = result(False)
        self.handlers = {}
        for name in ('api_restart_qbittorrent_container', 'api_clear_cookies',
                     'api_get_ips', 'api_delete_old_sessions', 'api_create_qbittorrent_cookie',
                     'api_create_prowlarr_cookie', 'api_logout_mam', 'api_qbittorrent_login',
                     '_qbittorrent_send_cookie_internal', 'api_qbittorrent_logout',
                     'api_prowlarr_login', 'api_prowlarr_send_cookie', 'api_prowlarr_logout'):
            self.handlers[name] = stack.enter_context(patch.object(service, name, return_value=self.ok))
        self.driver = Mock()
        stack.enter_context(patch.object(service, 'get_or_create_global_driver', return_value=self.driver))
        stack.enter_context(patch.object(service, 'session_submit'))
        self.open_form = stack.enter_context(patch.object(
            service, 'open_session_form', return_value=Mock(), create=True))

    def test_missing_form_preserves_sessions_and_does_not_interrupt_downloads(self):
        self.open_form.side_effect = RuntimeError('form unavailable')
        self.handlers['api_create_qbittorrent_cookie'].return_value = self.fail
        self.handlers['api_create_prowlarr_cookie'].return_value = self.fail
        self.assertFalse(service.run_fix_all_as_timer().get_json()['success'])
        for key in ('api_restart_qbittorrent_container', 'api_clear_cookies',
                    'api_delete_old_sessions', 'api_prowlarr_send_cookie',
                    '_qbittorrent_send_cookie_internal'):
            self.handlers[key].assert_not_called()
        self.history.assert_called_once()
        self.assertFalse(self.history.call_args.args[0])
        self.handlers['api_logout_mam'].assert_called_once()

    def test_failed_restart_never_creates_new_sessions(self):
        self.handlers['api_restart_qbittorrent_container'].return_value = self.fail
        self.assertFalse(service.api_fix_all().get_json()['success'])
        for key in ('api_create_qbittorrent_cookie', 'api_create_prowlarr_cookie',
                    'api_clear_cookies', 'api_delete_old_sessions'):
            self.handlers[key].assert_not_called()

    def test_never_push_stale_cookie_when_creation_fails(self):
        self.handlers['api_create_qbittorrent_cookie'].return_value = self.fail
        self.assertFalse(service.api_fix_all().get_json()['success'])
        self.handlers['_qbittorrent_send_cookie_internal'].assert_not_called()
        self.handlers['api_clear_cookies'].assert_not_called()
        self.handlers['api_logout_mam'].assert_called_once()

    def test_failed_prowlarr_creation_does_not_clear_or_send(self):
        self.handlers['api_create_prowlarr_cookie'].return_value = self.fail
        self.assertFalse(service.api_fix_prowlarr().get_json()['success'])
        for key in ('api_restart_qbittorrent_container', 'api_clear_cookies',
                    'api_delete_old_sessions', 'api_prowlarr_send_cookie'):
            self.handlers[key].assert_not_called()

    def test_quick_fix_skips_push_on_login_failure(self):
        self.handlers['api_qbittorrent_login'].return_value = self.fail
        self.assertFalse(service.api_fix_myanonamouse().get_json()['success'])
        self.handlers['_qbittorrent_send_cookie_internal'].assert_not_called()
        self.handlers['api_clear_cookies'].assert_not_called()

    def test_scheduled_success_reports_both_pushes_once(self):
        self.assertTrue(service.run_fix_all_as_timer().get_json()['success'])
        for key in ('api_restart_qbittorrent_container', 'api_create_qbittorrent_cookie',
                    'api_create_prowlarr_cookie', '_qbittorrent_send_cookie_internal',
                    'api_prowlarr_send_cookie', 'api_logout_mam', 'api_prowlarr_logout'):
            self.handlers[key].assert_called_once()
        self.handlers['api_clear_cookies'].assert_not_called()
        self.history.assert_called_once()
        self.assertTrue(self.history.call_args.args[0])

    def test_login_probe_exception_stops_both_updates(self):
        from mam_session import SessionPageError
        self.open_form.side_effect = SessionPageError('MAM needs manual sign-in.')
        data = service.api_fix_all().get_json()
        self.assertFalse(data['success'])
        self.assertEqual(data['message'], 'MAM needs manual sign-in.')
        self.handlers['api_restart_qbittorrent_container'].assert_not_called()
        self.handlers['api_delete_old_sessions'].assert_not_called()
        self.handlers['api_clear_cookies'].assert_not_called()
        self.handlers['api_logout_mam'].assert_called_once()

    def test_policy_page_stops_scheduled_run_before_restart_or_cookie_changes(self):
        from mam_session import check_location
        self.open_form.side_effect = lambda *_: check_location(
            'https://www.myanonamouse.net/changes/agree.php?returnto=redacted')
        result = service.run_fix_all_as_timer().get_json()
        self.assertFalse(result['success'])
        self.assertIn('Review MAM policy changes', result['message'])
        self.assertNotIn('returnto', str(result))
        self.assertIn('Review MAM policy changes', self.history.call_args.args[1][0]['message'])
        for name, handler in self.handlers.items():
            if name != 'api_logout_mam':
                handler.assert_not_called()

    def test_recovery_can_use_verified_vpn_without_restart(self):
        data = service.renew_sessions('Recovery', renew_qb=True, renew_prowlarr=True,
                                      restart=False).get_json()
        self.assertTrue(data['success'])
        self.handlers['api_restart_qbittorrent_container'].assert_not_called()
        for key in ('api_qbittorrent_login', 'api_qbittorrent_logout',
                    '_qbittorrent_send_cookie_internal', 'api_prowlarr_send_cookie'):
            self.handlers[key].assert_called_once()

    def test_no_update_if_vpn_verification_fails(self):
        self.handlers['api_qbittorrent_login'].return_value = self.fail
        self.assertFalse(service.api_fix_all().get_json()['success'])
        for key in ('api_create_qbittorrent_cookie', 'api_create_prowlarr_cookie',
                    'api_prowlarr_send_cookie', '_qbittorrent_send_cookie_internal'):
            self.handlers[key].assert_not_called()

    def test_no_overlap_between_timer_and_manual(self):
        with service.renewal_lock:
            self.assertFalse(service.run_fix_all_as_timer().get_json()['success'])
        self.open_form.assert_not_called()
        self.handlers['api_restart_qbittorrent_container'].assert_not_called()

    def test_registration_failure_is_visible_in_timer_history(self):
        self.handlers['_qbittorrent_send_cookie_internal'].return_value = self.fail
        with patch.object(service, 'session_guard') as guard:
            guard.marker.exists.return_value = True
            result = service.run_fix_all_as_timer().get_json()
        self.assertFalse(result['success'])
        self.assertIn('Fix MyAnonamouse', result['steps'][-1]['message'])
        self.assertIn('session held', self.history.call_args.args[1][-1]['name'])

    def test_standalone_send_does_not_overlap_timer(self):
        with service.renewal_lock:
            self.assertFalse(service.api_qbittorrent_send_cookie().get_json()['success'])
        self.handlers['_qbittorrent_send_cookie_internal'].assert_not_called()

    def test_stale_prowlarr_value_never_pushed_during_partial_run(self):
        self.handlers['api_create_prowlarr_cookie'].return_value = self.fail
        self.assertFalse(service.api_fix_all().get_json()['success'])
        self.handlers['_qbittorrent_send_cookie_internal'].assert_called_once()
        self.handlers['api_prowlarr_login'].assert_not_called()
        self.handlers['api_prowlarr_send_cookie'].assert_not_called()

    def test_bad_cookie_response_preserves_original_settings(self):
        from mam_session import SessionPageError
        with patch.object(service, 'read_session_value', side_effect=SessionPageError('No value')):
            result = service.create_session_cookie('qBittorrent', '192.0.2.15', True, True, 'qBittorrent')
        self.assertFalse(result['success'])
        self.assertEqual(self.saved['qbittorrent_session_cookie'], 'synthetic-old-q')
        self.assertEqual(self.saved['prowlarr_session_cookie'], 'synthetic-old-p')

    def test_one_new_session_preserves_other_and_does_not_expose_value(self):
        value = 'synthetic-only-' * 5
        with patch.object(service, 'read_session_value', return_value=value):
            result = service.create_session_cookie('Prowlarr', '192.0.2.5', False, False, 'Prowlarr')
        self.assertTrue(result['success'])
        self.assertNotIn(value, str(result))
        self.assertEqual(self.saved['qbittorrent_session_cookie'], 'synthetic-old-q')
        self.assertEqual(self.saved['prowlarr_session_cookie'], value)


if __name__ == '__main__':
    unittest.main()
