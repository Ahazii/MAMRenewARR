"""MAM web form detection. Do not treat a redirect alone as a successful login."""
from urllib.parse import urljoin, urlsplit

from selenium.common.exceptions import StaleElementReferenceException, TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

SECURITY = 'https://www.myanonamouse.net/preferences/index.php?view=security'
HOSTS = {'www.myanonamouse.net', 'myanonamouse.net'}


class SessionPageError(RuntimeError):
    """A diagnostic that can safely appear in the run history."""


def check_location(url):
    location = urlsplit(url)
    if (location.scheme != 'https' or location.hostname not in HOSTS or
            location.port not in (443, None) or location.username is not None):
        raise SessionPageError('Unexpected MAM page. Check the configured URLs.')
    # This is an account decision. Never click or submit the policy form.
    if location.path.rstrip('/') == '/changes/agree.php':
        raise SessionPageError(
            'Review MAM policy changes in your browser. '
            'Retry when Preferences > Security opens normally.')


def visible(scope, selector):
    return [item for item in scope.find_elements(By.CSS_SELECTOR, selector)
            if item.is_displayed() and item.is_enabled()]


def find_session_form(driver):
    """Match the controls together, independent of title, CSS class and table layout."""
    matches = []
    for address in visible(driver, 'input#iip'):
        # The label is a textarea on MAM. Its inner table ends before Submit.
        # Stay inside the same form even if an outer table spans multiple forms.
        containers = (address.find_elements(By.XPATH, './ancestor::form[1]') or
                      address.find_elements(By.XPATH, './ancestor::table[1]'))
        if not containers:
            continue
        container = containers[0]
        if all(len(visible(container, selector)) == 1 for selector in (
            'input#sLabel, textarea#sLabel',
            'input[name="asn"][value="yes"]', 'input[name="asn"][value="no"]',
            'input[name="dynSeed"][value="yes"]', 'input[name="dynSeed"][value="no"]',
        )):
            matches.append(container)
    if len(matches) > 1:
        raise SessionPageError('Multiple session forms. Check MAM security settings.')
    return matches[0] if matches else None


def session_submit(form):
    buttons = visible(form, 'input[type="submit"], button[type="submit"]')
    labelled = [b for b in buttons if (b.get_attribute('value') or b.text or '').strip().lower()
                in ('submit changes!', 'submit changes', 'create session')]
    if len(labelled) == 1:
        action = labelled[0].get_dom_attribute('formaction')
        parents = labelled[0].find_elements(By.XPATH, './ancestor::form[1]')
        if action is None and parents:
            action = parents[0].get_dom_attribute('action')
        if action:
            check_location(urljoin(SECURITY, action))
        return labelled[0]
    raise SessionPageError('MAM session submit button not identified.')


def _page(driver):
    check_location(driver.current_url)
    if (driver.title.lower().startswith(('just a moment', 'attention required')) or
            driver.find_elements(By.CSS_SELECTOR, '#challenge-form, #cf-challenge-running')):
        raise SessionPageError('MAM requires a browser check. Sign in manually.')
    if visible(driver, 'input[autocomplete="one-time-code"]'):
        raise SessionPageError('MAM needs a sign-in code. Sign in manually.')
    if visible(driver, 'input[name="password"]') and visible(driver, 'input[name="email"]'):
        return 'login'
    if visible(driver, 'input#iip') or driver.find_elements(By.CSS_SELECTOR, 'table.sessions'):
        return 'security'
    if visible(driver, 'a[href*="login.php"]'):
        return 'login-link'
    return False


def _wait(driver, test, message, timeout=12):
    try:
        return WebDriverWait(driver, timeout, ignored_exceptions=(StaleElementReferenceException,)).until(test)
    except TimeoutException:
        raise SessionPageError(message) from None


def ensure_mam_login(driver, settings):
    """Open the protected page first. Submit the normal login form at most once."""
    security = settings.get('security_page') or SECURITY
    check_location(security)
    driver.get(security)
    state = _wait(driver, _page, 'MAM security page unavailable. Check sign-in.')
    if state == 'security':
        return True
    if state == 'login-link':
        driver.get(urljoin(security, '/login.php'))
        _wait(driver, lambda d: _page(d) == 'login', 'MAM login form unavailable.')
    if not settings.get('mam_username') or not settings.get('mam_password'):
        raise SessionPageError('MAM credentials are missing.')
    password = visible(driver, 'input[name="password"]')[0]
    form = password.find_element(By.XPATH, './ancestor::form[1]')
    check_location(urljoin(driver.current_url, form.get_attribute('action') or ''))
    email = visible(form, 'input[name="email"]')
    submit = visible(form, 'input[type="submit"], button[type="submit"]')
    if len(email) != 1 or len(submit) != 1:
        raise SessionPageError('MAM login form is ambiguous.')
    override = submit[0].get_dom_attribute('formaction')
    if override:
        check_location(urljoin(driver.current_url, override))
    email[0].clear()
    email[0].send_keys(settings['mam_username'])
    password.clear()
    password.send_keys(settings['mam_password'])
    remember = visible(form, 'input[name="rememberMe"]')
    if remember and not remember[0].is_selected():
        remember[0].click()
    submit[0].click()

    def submitted(browser):
        check_location(browser.current_url)
        try:
            return not password.is_displayed()
        except StaleElementReferenceException:
            return True

    _wait(driver, submitted, 'MAM sign-in not confirmed. Check your login.')
    check_location(driver.current_url)
    state = _page(driver)
    if state == 'login':
        raise SessionPageError('MAM sign-in not confirmed. Check your login.')
    if state != 'security':
        driver.get(security)
    if _wait(driver, _page, 'MAM security page missing after sign-in.') != 'security':
        raise SessionPageError('MAM returned to login. Check your account.')
    return True


def open_session_form(driver, settings):
    if driver is None:
        raise SessionPageError('MAM browser could not start.')
    ensure_mam_login(driver, settings)

    def ready(browser):
        check_location(browser.current_url)
        form = find_session_form(browser)
        if form:
            session_submit(form)
            return form
        return False

    return _wait(driver, ready, 'MAM session controls missing. Check account limits.')


def read_session_value(driver):
    """Do not save partial responses, multiple values or unrelated text."""
    def token(browser):
        check_location(browser.current_url)
        boxes = [el for el in browser.find_elements(By.CSS_SELECTOR, 'textarea[cols="100"][rows="10"]')
                 if el.is_displayed()]
        if len(boxes) > 1:
            raise SessionPageError('Ambiguous MAM session response.')
        if not boxes:
            return False
        value = (boxes[0].get_attribute('value') or '').strip()
        if len(value) < 50:
            return False
        if any(ord(c) < 33 or ord(c) > 126 or c in '";,\\' for c in value):
            raise SessionPageError('Invalid MAM session response.')
        return value
    return _wait(driver, token, 'MAM did not return a new session value.')
