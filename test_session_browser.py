"""Optional headless test. Set CHROMEDRIVER to a matching local executable."""
import json
import os
import unittest
from unittest.mock import patch
from urllib.parse import quote

from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

from mam_session import open_session_form, SessionPageError, SECURITY, session_submit, read_session_value

FIELDS = """
  <input id="iip"><input id="sLabel">
  <input type=radio name="asn" value="yes"><input type=radio name="asn" value="no">
  <input type=radio name="dynSeed" value="yes"><input type=radio name="dynSeed" value="no">
  <input type="submit" value="Submit changes!">
"""
FORM = '<form onsubmit="return false">' + FIELDS + '</form>'
DRIVER = os.environ.get('CHROMEDRIVER')


class Page:
    """Serve synthetic pages from memory without any account or network."""
    def __init__(self, driver, html, location=SECURITY):
        self.driver = driver
        self.html = html
        self.current_url = location

    def get(self, _url):
        self.driver.get('data:text/html;charset=utf-8,' + quote(self.html))

    def __getattr__(self, key):
        return getattr(self.driver, key)


@unittest.skipUnless(DRIVER, 'Set CHROMEDRIVER to a local executable')
class BrowserChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        options = webdriver.ChromeOptions()
        for arg in ('--headless', '--disable-background-networking', '--disable-dev-shm-usage',
                    '--disable-extensions', '--host-resolver-rules=MAP * ~NOTFOUND'):
            options.add_argument(arg)
        if hasattr(os, 'geteuid') and os.geteuid() == 0:
            options.add_argument('--no-sandbox')
        cls.driver = webdriver.Chrome(service=Service(DRIVER), options=options)
        cls.addClassCleanup(cls.driver.quit)

    def test_renamed_delayed_form_ignores_unrelated_submit(self):
        page = Page(self.driver, '<table class="sessions"></table>'
                    '<form><input type=submit value="Delete"></form><h3>Manage clients</h3>'
                    '<script>setTimeout(()=>document.body.insertAdjacentHTML("beforeend",'
                    + json.dumps(FORM) + '), 650)</script>')
        form = open_session_form(page, {})
        self.assertEqual(session_submit(form).get_attribute('value'), 'Submit changes!')

    def test_original_table_layout(self):
        page = Page(self.driver, '<table><tr><td class="row2">Create session</td></tr>'
                    '<tr><td>' + FIELDS + '</td></tr></table>')
        self.assertEqual(open_session_form(page, {}).tag_name, 'table')

    def test_multiline_label_and_submit_outside_nested_table(self):
        fields, submit = FIELDS.split('<input type="submit"')
        fields = fields.replace('<input id="sLabel">', '<textarea id="sLabel"></textarea>')
        page = Page(self.driver, '<form><input type=submit value="Submit changes!"></form>'
                    '<form id="sessions"><table><tr><td><table><tr><td>' + fields +
                    '</td></tr></table><input type="submit"' + submit + '</td></tr></table></form>')
        form = open_session_form(page, {})
        self.assertEqual(form.get_attribute('id'), 'sessions')
        form.find_element(By.ID, 'sLabel').send_keys('test-client')
        self.assertEqual(form.find_element(By.ID, 'sLabel').get_attribute('value'), 'test-client')
        self.assertEqual(session_submit(form).find_element(By.XPATH, './ancestor::form[1]'), form)

    def test_do_not_borrow_submit_from_adjacent_form(self):
        fields = FIELDS.split('<input type="submit"')[0]
        page = Page(self.driver, '<table><tr><td><form>' + fields + '</form>'
                    '<form><input type=submit value="Submit changes!"></form></td></tr></table>')
        with self.assertRaisesRegex(SessionPageError, 'button'):
            open_session_form(page, {})

    def test_generic_login_redirects_to_security(self):
        html = ('<form action="https://www.myanonamouse.net/login.php">'
                '<input name=email><input name=password type=password>'
                '<input type=submit value="Sign in"></form>'
                '<script>document.forms[0].onsubmit=e=>{e.preventDefault();'
                'document.body.innerHTML=' + json.dumps(FORM) + '}</script>')
        form = open_session_form(Page(self.driver, html),
                                 dict(mam_username='test', mam_password='fake'))
        self.assertEqual(form.tag_name, 'form')

    def test_challenge_does_not_attempt_credentials(self):
        page = Page(self.driver, '<title>Just a moment...</title>'
                    '<input name=email><input name=password type=password>')
        with self.assertRaisesRegex(SessionPageError, 'browser check'):
            open_session_form(page, dict(mam_username='test', mam_password='fake'))
        self.assertEqual(page.find_element(By.NAME, 'email').get_attribute('value'), '')

    def test_policy_redirect_stops_before_interacting(self):
        for destination in ('/changes/agree.php', '/changes/agree.php?returnto=%2Fpreferences%2F'):
            with self.subTest(destination=destination):
                page = Page(self.driver, '<form><input name=email><input name=password type=password>'
                            '<input type=submit></form>' + FORM,
                            'https://www.myanonamouse.net' + destination)
                with self.assertRaisesRegex(SessionPageError, 'Review MAM policy changes'):
                    open_session_form(page, dict(mam_username='synthetic', mam_password='synthetic'))
                self.assertEqual(page.find_element(By.NAME, 'email').get_attribute('value'), '')

    def test_unknown_redirect(self):
        with self.assertRaisesRegex(SessionPageError, 'Unexpected'):
            open_session_form(Page(self.driver, FORM, 'https://example.invalid/'), {})

    def test_ambiguous_controls_rejected(self):
        with self.assertRaisesRegex(SessionPageError, 'Multiple'):
            open_session_form(Page(self.driver, FORM * 2), {})

    def test_missing_fields_does_not_use_another_form(self):
        page = Page(self.driver, FORM.replace('id="sLabel"', 'id="other"') +
                    '<form><input id="sLabel"></form>')
        with patch('mam_session.WebDriverWait',
                   lambda d, timeout, **kwargs: WebDriverWait(d, 1, **kwargs)):
            with self.assertRaisesRegex(SessionPageError, 'controls missing'):
                open_session_form(page, {})

    def test_unrelated_form_submission_rejected(self):
        with self.assertRaisesRegex(SessionPageError, 'button'):
            open_session_form(Page(self.driver, FORM.replace('Submit changes!', 'Delete')), {})

    def test_form_with_foreign_action_rejected(self):
        html = FORM.replace('<form ', '<form action="https://example.invalid/" ')
        with self.assertRaisesRegex(SessionPageError, 'Unexpected'):
            open_session_form(Page(self.driver, html), {})

    def test_delayed_response(self):
        value = 'synthetic.' * 8
        page = Page(self.driver, '<textarea rows="10" cols="100"></textarea>'
                    '<script>setTimeout(()=>document.querySelector("textarea").value='
                    + json.dumps(value) + ', 450)</script>')
        page.get(SECURITY)
        self.assertEqual(read_session_value(page), value)

    def test_ambiguous_response(self):
        page = Page(self.driver, '<textarea rows="10" cols="100"></textarea>' * 2)
        page.get(SECURITY)
        with self.assertRaisesRegex(SessionPageError, 'Ambiguous'):
            read_session_value(page)

    def test_invalid_response(self):
        page = Page(self.driver, '<textarea rows="10" cols="100">' + 'bad value ' * 7 + '</textarea>')
        page.get(SECURITY)
        with self.assertRaisesRegex(SessionPageError, 'Invalid'):
            read_session_value(page)
