"""Authenticated EZproxy browser session (persistent Chromium profile).

Login chain (spike-verified 2026-08-30, spec 'Spike-verified constants'):
proxy AUP page (the AUP_BUTTON) -> login.microsoftonline.com (email) ->
IDP_HOST ADFS (password) -> 'Stay signed in?' Yes. No MFA fired on the
spike run; if one ever does, MfaRequired tells the caller to rerun with
--headed so the operator can approve it once (profile persists after).

Institutional access is configured through CITE_PLACEMENT_* variables (read
from the process env, then the Windows User scope); see README "Requirements".
"""
import os
import time
import urllib.parse
from pathlib import Path


class MfaRequired(RuntimeError):
    pass


class ProxyStall(RuntimeError):
    """The proxy /login page never redirected and no auth page was ever
    shown: EZproxy is refusing to proxy this URL (host not in its database,
    or an error page), which is that WORK's failure, never the operator's."""
    pass


def get_user_env(name: str) -> str | None:
    """Process env first, then Windows User scope (a long-lived parent shell
    may predate the setx and not carry the vars)."""
    v = os.environ.get(name)
    if v:
        return v
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


CACHE_ROOT_DEFAULT = Path.home() / ".claude-local" / "cite-placement"
PROFILE_DIR = Path(os.environ.get("CITE_PLACEMENT_CACHE_ROOT",
                                  str(CACHE_ROOT_DEFAULT))) / "browser-profile"
# Institutional access configuration. Each value falls back to the library
# the skill was built against; set the CITE_PLACEMENT_* variable for another
# institution (User scope on Windows so a fresh shell sees it).
PROXY_PREFIX = get_user_env("CITE_PLACEMENT_EZPROXY_PREFIX") \
    or "https://ezproxy.example.edu/login?url="
PROXY_HOST = urllib.parse.urlparse(PROXY_PREFIX).netloc.casefold()
IDP_HOST = get_user_env("CITE_PLACEMENT_IDP_HOST") or "adfs.example.edu"
AUP_BUTTON = get_user_env("CITE_PLACEMENT_PROXY_AUP_BUTTON") or "Staff Login"
LIBKEY_LIBRARY = get_user_env("CITE_PLACEMENT_LIBKEY_LIBRARY") or "0"
LOGIN_HOSTS = (PROXY_HOST + "/login", "login.microsoftonline.com", IDP_HOST)


def proxy_credential(which: str) -> str | None:
    """CITE_PLACEMENT_PROXY_USER / _PASS."""
    return get_user_env("CITE_PLACEMENT_PROXY_" + which)


class ProxySession:
    def __init__(self):
        self._pw = self.context = self.page = None

    def start(self, headed: bool = False):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        self.context = self._pw.chromium.launch_persistent_context(
            str(PROFILE_DIR), headless=not headed, accept_downloads=True)
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        return self

    def _aup_button(self):
        return self.page.get_by_role("button", name=AUP_BUTTON)

    def _on_login(self) -> bool:
        if any(h in self.page.url for h in LOGIN_HOSTS):
            return True
        try:  # the AUP gate can render under a non-proxy URL (popup chains)
            return self._aup_button().is_visible(timeout=500)
        except Exception:
            return False

    def _drive_login(self, timeout_s: float = 90.0):
        user = proxy_credential("USER")
        pw = proxy_credential("PASS")
        if not (user and pw):
            raise RuntimeError("CITE_PLACEMENT_PROXY_USER / CITE_PLACEMENT_PROXY_PASS "
                               "env vars not set")
        deadline = time.time() + timeout_s
        saw_auth = False  # an MS/ADFS/AUP page appeared: a stall is then the
        # auth flow's (operator acts); a stall spent ENTIRELY on the proxy
        # /login URL is EZproxy refusing to proxy that target (live 2026-08-30:
        # an OA repository host killed whole runs as phantom "MFA")
        while self._on_login():
            url = self.page.url
            if "login.microsoftonline.com" in url or IDP_HOST in url:
                saw_auth = True
            if time.time() > deadline:
                if saw_auth:
                    raise MfaRequired(f"login did not complete; stuck at {self.page.url} "
                                      "(possible MFA) — rerun acquire with --headed")
                raise ProxyStall(f"proxy never redirected; stuck at {self.page.url} "
                                 "(EZproxy likely refuses to proxy this host)")
            try:
                aup = self._aup_button()
                if aup.is_visible(timeout=1500):  # content-driven: URL varies
                    saw_auth = True
                    aup.click(timeout=8000)
                elif "login.microsoftonline.com" in url:
                    # MUST be the MS-specific field, never a generic first
                    # textbox: locators are late-bound, and silent SSO can
                    # finish the redirect between the url read and the fill —
                    # a generic locator then types the email into whatever
                    # page arrived (observed 2026-08-30: OUP's search-within-
                    # book box, turning the landing page into search results)
                    box = self.page.locator('input[name="loginfmt"]')
                    if box.is_visible(timeout=4000) and not box.input_value():
                        box.fill(user)
                        self.page.keyboard.press("Enter")
                    yes = self.page.get_by_role("button", name="Yes")
                    if yes.is_visible(timeout=2000):  # "Stay signed in?"
                        try:
                            self.page.get_by_role("checkbox").first.check(timeout=1500)
                        except Exception:
                            pass
                        yes.click()
                elif IDP_HOST in url:
                    self.page.get_by_role("textbox", name="Password").fill(pw, timeout=8000)
                    self.page.keyboard.press("Enter")
            except Exception:
                pass  # page mid-transition; loop re-reads the URL
            time.sleep(2.0)

    def goto_and_settle(self, url: str, wait_s: float = 4.0):
        self.page.goto(url, wait_until="domcontentloaded", timeout=60000)
        time.sleep(wait_s)  # SPA render (LibKey) / redirect settle
        if self._on_login():
            self._drive_login()
            time.sleep(wait_s)
        return self.page

    def follow_link(self, selector: str, timeout_s: float = 45.0):
        """Click a link, adopt the tab it opens (LibKey's full-text hop is a
        popup that mints its access token client-side), drive any login the
        redirect chain hits, and return the settled page."""
        from playwright.sync_api import TimeoutError as PWTimeout
        try:
            with self.context.expect_page(timeout=8000) as np:
                self.page.click(selector, timeout=8000)
            self.page = np.value
        except PWTimeout:
            pass  # same-tab navigation
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            if self.page.is_closed():
                break
            u = self.page.url
            if self._on_login():
                self._drive_login()
            elif ("libkey.io" not in u and "thirdiron.com" not in u
                  and u != "about:blank"):
                break
            time.sleep(2.0)
        time.sleep(2.0)
        return self.page

    def fetch_pdf(self, url: str) -> bytes | None:
        r = self.context.request.get(url, timeout=120000)
        body = r.body()
        if r.ok and body[:5] == b"%PDF-":
            return body
        return None

    def evaluate(self, js: str):
        return self.page.evaluate(js)

    def close(self):
        try:
            if self.context:
                self.context.close()
        finally:
            if self._pw:
                self._pw.stop()


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        assert proxy_credential("USER"), "CITE_PLACEMENT_PROXY_USER not set"
        assert proxy_credential("PASS"), "CITE_PLACEMENT_PROXY_PASS not set"
        s = ProxySession().start(headed=False)
        s.page.goto("about:blank")
        s.close()
        print("proxy_session selftest OK (browser launches, creds present)")
