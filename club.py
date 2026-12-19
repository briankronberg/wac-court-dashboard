"""LCRAC (Spectrum) client for the WAC front-desk court dashboard.

The club's scheduler is an ASP.NET site that blocks plain HTTP clients,
so every API call is made from inside a real browser page via Playwright.

READ-ONLY: it only reads availability and member-directory data; it never
books, cancels or changes anything.

Credentials live in memory for the lifetime of the session only - never on
disk, never in logs.
"""
from __future__ import annotations

import asyncio
import threading
import time
from datetime import date

from playwright.async_api import async_playwright

LOGIN_USER = "#ctl00_pageContentHolder_loginControl_UserName"
LOGIN_PASS = "#ctl00_pageContentHolder_loginControl_Password"
LOGIN_BTN = "#ctl00_pageContentHolder_loginControl_Login"

# The site fires confirm()/alert() dialogs that freeze headless pages if
# nothing handles them (documented pitfall in the wac-court-booking skill).
SHIM = """
window.confirm = function () { return true; };
window.alert = function (m) { (window.__alerts = window.__alerts || []).push(String(m)); };
window.prompt = function () { return 'yes'; };
"""

# In-page fetch against the OLS web service: same-origin, so the session
# cookies ride along and Cloudflare sees a normal browser request.
API_JS = """
async ([op, body]) => {
  const r = await fetch('/LCRAC/Library/OlsService.asmx/' + op, {
    method: 'POST',
    headers: {'Content-Type': 'application/json; charset=utf-8',
              'X-Requested-With': 'XMLHttpRequest'},
    body: JSON.stringify(body)
  });
  const t = await r.text();
  try { return {status: r.status, d: JSON.parse(t).d}; }
  catch (e) { return {status: r.status, html: t.slice(0, 400)}; }
}
"""


class ClubError(Exception):
    """Sign-in / API failure. Messages are safe to show (no credentials)."""


class ClubSession:
    """A signed-in, read-only browser session against the club scheduler.

    Owns a dedicated asyncio event loop on its own thread so the HTTP
    server thread can call blocking methods without touching Playwright's
    loop affinity.
    """

    def __init__(self, cfg: dict, log=print, name_cache=None):
        self.cfg = cfg
        self.log = log
        self._cache = name_cache  # optional names.NameCache (persistent)
        self._loop = None
        self._thread = None
        self._pw = None
        self._browser = None
        self._ctx = None
        self._page = None
        self._user = None
        self._pass = None
        self._names = {}  # host_id -> full name (memory only, cleared on close)
        self._loop_ready = threading.Event()
        self.closed = False

    # ---- lifecycle ------------------------------------------------------

    def start(self, username: str, password: str) -> None:
        """Sign in (blocking; the site can take 10-30 s). Raises ClubError."""
        self._user, self._pass = username, password
        self._thread = threading.Thread(target=self._run_loop, name="lcrac", daemon=True)
        self._thread.start()
        if not self._loop_ready.wait(15):
            raise ClubError("the browser session thread did not start")
        self._run(self._login(), timeout=200)

    def _run_loop(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._loop_ready.set()
        self._loop.run_forever()

    def _run(self, coro, timeout=90):
        if not self._loop:
            raise ClubError("not signed in")
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=timeout)

    async def _login(self):
        self._pw = await async_playwright().start()
        try:
            self._browser = await self._pw.chromium.launch(headless=True, channel="msedge")
        except Exception:
            # No system Edge (or channel rejected): fall back to a bundled
            # Chromium if one was installed (setup.ps1 does this only when
            # Edge is missing).
            self._browser = await self._pw.chromium.launch(headless=True)
        self._ctx = await self._browser.new_context(viewport={"width": 1600, "height": 1000})
        await self._ctx.add_init_script(SHIM)
        self._page = await self._ctx.new_page()

        base = self.cfg["lcrac"]["base_url"]
        login_url = base + self.cfg["lcrac"].get("login_url", "/LCRAC/Login.aspx")
        await self._page.goto(login_url, wait_until="domcontentloaded", timeout=90_000)
        try:
            await self._page.wait_for_selector(LOGIN_USER, timeout=30_000)
            await self._page.fill(LOGIN_USER, self._user)
            await self._page.fill(LOGIN_PASS, self._pass)
            await self._page.click(LOGIN_BTN)
        except Exception:
            raise ClubError("the club sign-in page did not load its form") from None

        # The login POST can be slow; poll for the welcome line / URL change.
        error_seen = False
        for _ in range(75):  # up to ~150 s
            await asyncio.sleep(2)
            try:
                url = self._page.url
                body = await self._page.evaluate(
                    "document.body ? document.body.innerText.slice(0, 500) : ''")
            except Exception:
                continue  # postback in flight - normal
            low = (body or "").lower()
            if "welcome," in low or ("home.aspx" in url.lower() and "login" not in url.lower()):
                self.log("club scheduler: signed in")
                return
            if "login.aspx" in url.lower():
                # Wrong credentials show an inline error; a Cloudflare check
                # page resolves on its own, so keep waiting for those.
                if ("incorrect" in low or "invalid" in low) and "password" in low:
                    raise ClubError(
                        "the club scheduler rejected that username or password") from None
                error_seen = True
        raise ClubError(
            "the club scheduler took too long to sign in"
            + (" (check the network)" if error_seen else ""))

    async def _relogin(self):
        self.log("club scheduler: session lost, signing in again")
        await self._stop_browser()
        await self._login()

    async def _stop_browser(self):
        """Tear the old browser down before re-login: _login() replaces
        _pw/_browser/_ctx/_page, and without this every session loss on a
        long kiosk day would leak a browser process."""
        try:
            if self._page:
                await self._page.close()
        except Exception:
            pass
        try:
            if self._ctx:
                await self._ctx.close()
        except Exception:
            pass
        try:
            if self._browser:
                await self._browser.close()
        except Exception:
            pass
        try:
            if self._pw:
                await self._pw.stop()
        except Exception:
            pass
        self._page = self._ctx = self._browser = self._pw = None

    # ---- OLS web service --------------------------------------------------

    def api(self, op: str, body: dict, _retry: bool = True):
        """Call an OLS web-service operation from inside the page.

        Handles the site's session expiry (SESSIONLOST / bounce to the login
        page) by signing in once more. Returns the ``d`` payload
        (``{"Value": ..., "Message": ...}``).
        """
        if not self._page:
            raise ClubError("not signed in")
        try:
            r = self._run(self._page.evaluate(API_JS, [op, body]), timeout=120)
        except ClubError:
            raise
        except Exception as e:
            raise ClubError(f"club API call failed ({op}): {e}") from None

        d = r.get("d")
        msg = str((d or {}).get("Message", "")) if isinstance(d, dict) else ""
        if "session" in msg.lower():
            if _retry:
                self._run(self._relogin())
                return self.api(op, body, _retry=False)
            raise ClubError("club scheduler session expired and re-login failed")

        html = r.get("html")
        if html is not None:  # not JSON -> almost certainly bounced to login
            if _retry and ("login" in html.lower() or "signin" in html.lower()):
                self._run(self._relogin())
                return self.api(op, body, _retry=False)
            raise ClubError(f"club API call ({op}) did not return JSON")

        if d is None:
            raise ClubError(
                f"club API call ({op}) returned no data (HTTP {r.get('status')})")
        return d

    # ---- data --------------------------------------------------------------

    def fetch_day(self, day: date | None = None):
        """Today's court bookings + ball-machine intervals. Read-only."""
        day = day or date.today()
        day_str = f"{day.month}/{day.day}/{day.year}"
        site_id = self.cfg["lcrac"]["site_id"]
        res_ids = [c["resource_id"] for c in self.cfg["courts"] if c.get("resource_id")]

        d = self.api("GetSchedulerResourceAvailability",
                     {"siteId": site_id, "resourceIds": res_ids, "selectedDate": day_str})
        bookings = []
        for x in (d.get("Value") or []):
            for b in (x.get("BookingDetails") or []):
                bookings.append({
                    "resource_id": x.get("Id"),
                    "from": b.get("FromMinutes"),
                    "to": b.get("ToMinutes"),
                    "host_id": b.get("HostId"),
                    "host_name": b.get("HostName") or "",
                })

        # Ball machines are "providers"; their BookingDetails give the times a
        # club machine is out. The availability API does not tag bookings with
        # a service name, so machine use is detected by overlapping a court
        # booking with a machine interval (see server.py).
        machines = []
        prov_ids = self.cfg.get("machine_provider_ids") or []
        if prov_ids:
            try:
                d2 = self.api("GetSchedulerProviderAvailability",
                              {"siteId": site_id, "providerIds": prov_ids,
                               "selectedDate": day_str})
                for x in (d2.get("Value") or []):
                    for b in (x.get("BookingDetails") or []):
                        machines.append([b.get("FromMinutes"), b.get("ToMinutes")])
            except ClubError as e:
                self.log(f"club: ball-machine lookup failed ({e}) - machine badges off this round")
        # Per-minute availability: minutes the scheduler marks unavailable
        # with no member booking are club blocks (lessons, programs,
        # maintenance). AvailabilityInfo carries no reason field - just the
        # flag - so the board labels these "Blocked". Capture contiguous
        # false runs plus the operating window (first..last available
        # minute) so time outside club hours stays blank, not "Blocked".
        availability = []
        for x in (d.get("Value") or []):
            flags = [False] * 1440
            for a in (x.get("Availability") or []):
                t = a.get("TimeId")
                if isinstance(t, int) and 0 <= t < 1440:
                    flags[t] = bool(a.get("IsAvailable"))
            runs, s = [], None
            for m, f in enumerate(flags):
                if not f and s is None:
                    s = m
                elif f and s is not None:
                    runs.append([s, m])
                    s = None
            if s is not None:
                runs.append([s, 1440])
            op_s = next((m for m in range(1440) if flags[m]), None)
            op_e = next((m for m in range(1439, -1, -1) if flags[m]), None)
            availability.append({"resource_id": x.get("Id"), "false_runs": runs,
                                 "op_start": op_s, "op_end": op_e})
        return {"bookings": bookings, "machine_intervals": machines,
                "availability": availability}

    def _fetch_name(self, hid):
        """One directory lookup: host id -> full name ("" when unavailable)."""
        d = self.api("GetMemberOlsOverviewAll", {"memId": hid})
        v = d.get("Value")
        if isinstance(v, dict) and isinstance(v.get("MemberInfo"), dict):
            v = v["MemberInfo"]
        if not isinstance(v, dict):
            return ""
        return (v.get("Name") or " ".join(
            str(v.get(k) or "") for k in ("FirstName", "MiddleName", "LastName")
        ).strip()) or ""

    def resolve_names(self, host_ids):
        """Full names for member-host IDs via GetMemberOlsOverviewAll.

        The availability API only exposes a truncated host name ("Doe, J.");
        HostId + this directory call recover the full name ("Jane Doe") -
        for ANY member, not just the signed-in account's contacts.

        Cache rules: successes are cached (persistent NameCache when the
        server provides one, otherwise memory); failures are NEVER cached,
        so a transient error retries on the next refresh instead of pinning
        the truncated name on the board for the day.
        """
        out = {}
        missing = []
        for hid in host_ids:
            if hid is None:
                continue
            cached = self._cache.get(hid) if self._cache else self._names.get(hid)
            if cached:
                out[hid] = cached
            else:
                missing.append(hid)
        for hid in missing:
            try:
                name = self._fetch_name(hid)
            except ClubError as e:
                self.log(f"club: name lookup failed for host {hid} ({e}) - will retry next refresh")
                out[hid] = None
                time.sleep(0.15)
                continue
            if name:
                if self._cache:
                    self._cache.set(hid, name)
                else:
                    self._names[hid] = name
                out[hid] = name
            else:
                out[hid] = None
            time.sleep(0.15)
        if self._cache:
            self._cache.save()
        return out

    def refresh_all_names(self):
        """Daily background pass: re-resolve every cached host so names stay
        fresh and previously-failed lookups get another chance."""
        if not self._cache:
            return
        ids = list(self._cache.items().keys())
        if not ids:
            self._cache.mark_refreshed()
            return
        ok = 0
        for hid in ids:
            try:
                name = self._fetch_name(hid)
                if name:
                    self._cache.set(hid, name)
                    ok += 1
            except ClubError as e:
                self.log(f"club: daily name refresh skipped host {hid} ({e})")
            time.sleep(0.15)
        self._cache.mark_refreshed()
        self._cache.save()
        self.log(f"club: daily name refresh done ({ok}/{len(ids)} confirmed)")

    # ---- teardown ------------------------------------------------------------

    def close(self):
        if self.closed or not self._loop:
            return
        self.closed = True

        async def _shutdown():
            try:
                if self._ctx:
                    await self._ctx.close()
            except Exception:
                pass
            try:
                if self._browser:
                    await self._browser.close()
            except Exception:
                pass
            try:
                if self._pw:
                    await self._pw.stop()
            except Exception:
                pass

        try:
            self._run(_shutdown(), timeout=30)
        except Exception:
            pass
        try:
            self._loop.call_soon_threadsafe(self._loop.stop)
        except Exception:
            pass
        self._names.clear()
        self._user = self._pass = None