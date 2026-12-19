"""WAC front-desk court dashboard - local server.

Serves the dashboard page and keeps it fed from two READ-ONLY sources:

  * the club's Spectrum LCRAC scheduler (club.py - a real browser, because
    the site sits behind Cloudflare), and
  * the WAC+ (SHC) league API (leagues.py - plain HTTPS/JSON).

Credentials are entered on the page, held in server memory only, and wiped
on sign-out or server stop. Nothing credential-related is ever written to
disk. The server binds to 127.0.0.1 by default: it is meant to run on the
front-desk machine itself, with a kiosk browser pointed at it.

Resilience: credentials stay in memory for the day and a club-session
expiry re-logins automatically; a source failure keeps the last good board
on screen (red banner) and retries every minute instead of the normal
5-minute cadence.

The board payload carries ALL of a day's blocks (member + league) for the
full club day, in config court order, plus day_start_min / day_end_min and
the day's date. The client owns the visible view window and the day it
shows: today by default, with a day-navigation control moving one day at
a time (past days are cached and immutable; future days refetch at most
every 15 minutes). Port can be overridden with the WAC_DASH_PORT env var.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from datetime import date, datetime
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import club          # noqa: E402
import leagues       # noqa: E402
from names import NameCache  # noqa: E402


def load_cfg() -> dict:
    with open(os.path.join(HERE, "config.json"), encoding="utf-8") as f:
        return json.load(f)


CFG = load_cfg()

os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
_logger = logging.getLogger("wac-dashboard")
_logger.setLevel(logging.INFO)
_handler = RotatingFileHandler(
    os.path.join(HERE, "logs", "dashboard.log"),
    maxBytes=1_000_000, backupCount=3, encoding="utf-8")
_handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
_logger.addHandler(_handler)


def logmsg(s) -> None:
    _logger.info(str(s))
    print(time.strftime("[%H:%M:%S] ") + str(s), flush=True)


# Persistent member-name cache (host_id -> full name). Successes only;
# failures retry on the next refresh; re-resolved in the background at most
# once per day. The file is a convenience - a cold start just costs lookups.
NAME_CACHE = NameCache(os.path.join(HERE, "cache", "names.json"), log=logmsg)


# ---------------------------------------------------------------------------
# Shared state - memory only. Credentials never leave this process.
# ---------------------------------------------------------------------------

class State:
    def __init__(self):
        self.lock = threading.RLock()
        self.phase = "logged_out"   # logged_out | signing_in | ready | error
        self.message = ""
        self.club = None            # club.ClubSession
        self.shc = None             # leagues.ShcClient
        self.board = None           # last built board payload
        self.errors = {}            # {"lcrac": msg, "shc": msg, ...}
        self.last_refresh = None    # "HH:MM:SS"
        self.refreshing = False
        self.pending_creds = None   # creds for auto-retry after a network-failed sign-in (memory only)
        self.boards = {}            # date iso -> {"board","errors","last_refresh","fetched","loading"}
        self.name_refreshing = False


STATE = State()

WEB = os.path.join(HERE, "web")
_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


# ---------------------------------------------------------------------------
# Board building
# ---------------------------------------------------------------------------

def day_bounds() -> tuple[int, int]:
    """Full club day in minutes-from-midnight (defaults 5:00 AM .. 11:00 PM)."""
    return (
        int(CFG.get("day_start_min", 300)),
        int(CFG.get("day_end_min", 1380)),
    )


def truncate_pairwise(desc: str) -> str:
    """Doubles -> last names only ('A / B vs C / D' -> 'Smith/Jones v Williams/Hanes').

    Singles ('A vs B') keep full names - the truncation rule is for doubles.
    """
    if not desc or " vs " not in desc:
        return desc or ""
    left, right = desc.split(" vs ", 1)

    def side(s: str) -> str:
        parts = [p.strip() for p in s.split("/") if p.strip()]
        if len(parts) >= 2:
            return "/".join(p.split()[-1] for p in parts)
        return s.strip()

    return f"{side(left)} v {side(right)}"


def _machine_overlap(frm: int, to: int, intervals) -> bool:
    """True when a club ball machine is out for >=50% of the booking."""
    if to <= frm:
        return False
    ov = 0
    for iv in intervals or []:
        try:
            s, e = int(iv[0]), int(iv[1])
        except Exception:
            continue
        ov += max(0, min(to, e) - max(frm, s))
    return ov >= 0.5 * (to - frm)


def mk_block(kind: str, start, end, names: str, league=None,
             machine: bool = False) -> dict:
    """One board block. The shape lives here so the call sites below cannot
    drift apart (kind/start/end/names/league/machine travel together)."""
    return {"kind": kind, "start": start, "end": end, "names": names,
            "league": league, "machine": machine}


def build_board(day, bookings, machine_intervals, league_matches,
                availability=None) -> dict:
    """Full-day board payload: ALL of the day's blocks, no view window.

    The client owns the visible window and slices this payload itself, so
    scrolling earlier/later never refetches. Blocks are kept in full
    (unclipped) minute ranges; courts come back in config order.
    """
    day_start, day_end = day_bounds()
    cells: dict[str, dict] = {}
    order = []
    for c in CFG["courts"]:
        cells[c["key"]] = {
            "key": c["key"], "label": c["label"],
            "resource_id": c.get("resource_id"), "blocks": [],
            "note": None if c.get("resource_id") else "Not bookable online",
            "op_start": None, "op_end": None,
        }
        order.append(c["key"])
    by_res = {c["resource_id"]: c["key"] for c in CFG["courts"] if c.get("resource_id")}

    # Member bookings (club scheduler). The API exposes only the host, with a
    # truncated name; resolve HostId -> full name via the member directory.
    host_ids = sorted({b.get("host_id") for b in bookings if b.get("host_id")})
    names = {}
    if host_ids and STATE.club:
        try:
            names = STATE.club.resolve_names(host_ids)
        except Exception as e:
            logmsg(f"name resolution skipped: {e}")
    for b in bookings:
        key = by_res.get(b.get("resource_id"))
        if not key or b.get("from") is None or b.get("to") is None:
            continue
        frm, to = int(b["from"]), int(b["to"])
        full = names.get(b.get("host_id"))
        cells[key]["blocks"].append(mk_block(
            "member", frm, to,
            full or (b.get("host_name") or "Reserved"),
            machine=_machine_overlap(frm, to, machine_intervals)))

    # League matches (WAC+), mapped layout code -> physical court.
    cmap = {k: v for k, v in (CFG.get("league_court_map") or {}).items() if v}
    for m in league_matches:
        key = cmap.get(m.get("court_code"))
        if not key or key not in cells:
            continue  # unconfirmed court codes are never rendered (README)
        cells[key]["blocks"].append(mk_block(
            "league", m.get("start_min"), m.get("end_min"),
            truncate_pairwise(m.get("desc") or ""), league=m.get("league")))

    # Blocked minutes: unavailable with no member booking and no league
    # match (lessons, programs, maintenance). The scheduler exposes no
    # reason, so these blocks just say "Blocked". Clamped to the court's
    # operating window (first..last available minute); slivers under 20 min
    # (setup/teardown around a booking) are dropped.
    for a in availability or []:
        key = by_res.get(a.get("resource_id"))
        if not key or key not in cells:
            continue
        op_s, op_e = a.get("op_start"), a.get("op_end")
        cells[key]["op_start"], cells[key]["op_end"] = op_s, op_e
        if op_s is None or op_e is None:
            continue  # court not open at all today
        taken = [(b["start"], b["end"]) for b in cells[key]["blocks"]]
        for (fs, fe) in a.get("false_runs") or []:
            s, e = max(fs, op_s), min(fe, op_e + 1)
            if e <= s:
                continue
            segs = [[s, e]]
            for (ts, te) in taken:
                nxt = []
                for (ss, se) in segs:
                    if te <= ss or ts >= se:
                        nxt.append([ss, se])
                        continue
                    if ts > ss:
                        nxt.append([ss, ts])
                    if te < se:
                        nxt.append([te, se])
                segs = nxt
            for (ss, se) in segs:
                if se - ss >= 20:
                    cells[key]["blocks"].append(
                        mk_block("blocked", ss, se, "Blocked"))

    # Keep every block of the day (sorted by start); drop only unusable ones.
    for key in order:
        blocks = []
        for b in cells[key]["blocks"]:
            s, e = b.get("start"), b.get("end")
            if s is None or e is None or int(e) <= int(s):
                continue
            b = dict(b)
            b["start"], b["end"] = int(s), int(e)
            blocks.append(b)
        cells[key]["blocks"] = sorted(blocks, key=lambda b: b["start"])

    w = CFG.get("window", {})
    return {
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "date": day.isoformat(),
        "is_today": day == date.today(),
        "day_start_min": day_start,
        "day_end_min": day_end,
        "view_defaults": {
            "lookback_minutes": int(w.get("lookback_minutes", 30)),
            "total_minutes": int(w.get("total_minutes", 150)),
            "row_minutes": int(w.get("row_minutes", 30)),
        },
        "courts": [cells[k] for k in order],
        "errors": dict(STATE.errors),
        "last_refresh": STATE.last_refresh,
    }


RANGE_DAYS = 365          # day-navigation bounds (the scheduler API itself
                          # accepts dates years in both directions)
NON_TODAY_TTL = 15 * 60   # seconds; non-today boards refetch at most this often


def today_iso() -> str:
    return date.today().isoformat()


def _entry(iso: str) -> dict:
    """The boards-dict slot for a date (created on first touch)."""
    return STATE.boards.setdefault(iso, {
        "board": None, "errors": {}, "last_refresh": None,
        "fetched": None, "loading": False,
    })


def _mirror_today(iso: str, entry: dict) -> None:
    """Keep the legacy STATE.board/errors/last_refresh in sync with today's
    entry (they feed /api/status and the refresh loop's fast-retry check)."""
    if iso == today_iso():
        STATE.board = entry["board"]
        STATE.errors = dict(entry["errors"])
        STATE.last_refresh = entry["last_refresh"]


def _fetch_day(day):
    """Pull one day from both sources. Returns (data, errors); a failed
    source yields its error message, the other's data still counts."""
    errors = {}
    bookings, machines, availability, matches = [], [], [], []
    if STATE.club:
        try:
            d = STATE.club.fetch_day(day)
            bookings, machines = d["bookings"], d["machine_intervals"]
            availability = d.get("availability") or []
        except Exception as e:
            errors["lcrac"] = str(e)
            logmsg(f"LCRAC refresh failed ({day}): {e}")
    if STATE.shc:
        try:
            matches = STATE.shc.fetch_day(day)
            logmsg(f"WAC+: {len(matches)} league matches on {day}")
        except Exception as e:
            errors["shc"] = str(e)
            logmsg(f"WAC+ refresh failed ({day}): {e}")
    return bookings, machines, availability, matches, errors


def do_refresh(day=None) -> None:
    day = day or date.today()
    iso = day.isoformat()
    bookings, machines, availability, matches, errors = _fetch_day(day)
    entry = _entry(iso)
    if errors and entry["board"] is not None:
        # A source failed: keep the last good board on screen (the red
        # banner explains; refresh_loop retries every minute) instead of
        # overwriting the display with an empty board.
        with STATE.lock:
            entry["errors"] = dict(errors)
            entry["board"]["errors"] = dict(errors)
            entry["loading"] = False
            _mirror_today(iso, entry)
        logmsg("refresh incomplete - keeping last good board; fast retries active")
        return
    try:
        board = build_board(day, bookings, machines, matches, availability)
        with STATE.lock:
            entry["board"] = board
            entry["errors"] = errors
            entry["last_refresh"] = time.strftime("%H:%M:%S")
            entry["fetched"] = time.time()
            entry["loading"] = False
            _mirror_today(iso, entry)
    except Exception as e:
        logmsg(f"board build failed ({day}): {e}")
        with STATE.lock:
            entry["errors"]["board"] = str(e)
            entry["loading"] = False
            _mirror_today(iso, entry)


def _day_worker(day) -> None:
    """Background fetch for a navigated-to day (one at a time per date)."""
    try:
        do_refresh(day)
    except Exception as e:
        logmsg(f"day fetch failed ({day}): {e}")
        with STATE.lock:
            _entry(day.isoformat())["loading"] = False


def _maybe_refresh_names() -> None:
    """Once-per-day background pass over the cached member names, so names
    stay fresh and previously-failed lookups get another chance. On-demand
    lookups cover everyone else in the meantime."""
    if not NAME_CACHE.needs_daily_refresh():
        return
    with STATE.lock:
        if STATE.name_refreshing or not STATE.club:
            return
        STATE.name_refreshing = True
    sess = STATE.club

    def _work():
        try:
            sess.refresh_all_names()
        except Exception as e:
            logmsg(f"daily name refresh failed: {e}")
        finally:
            with STATE.lock:
                STATE.name_refreshing = False

    threading.Thread(target=_work, name="names-daily", daemon=True).start()


def refresh_loop() -> None:
    normal = max(1, int(CFG.get("refresh_minutes", 5))) * 60
    retry = max(5, int(CFG.get("retry_seconds", 60)))
    while True:
        with STATE.lock:
            fast = bool(STATE.errors) or (
                STATE.phase == "error" and STATE.pending_creds)
            act = None
            if not STATE.refreshing:
                if STATE.phase == "ready":
                    act = "refresh"
                elif STATE.phase == "error" and STATE.pending_creds:
                    act = "login"   # network-failed sign-in: retry with cached creds
                if act:
                    STATE.refreshing = True
        time.sleep(retry if fast else normal)
        if act is None:
            continue
        try:
            if act == "refresh":
                do_refresh()
                _maybe_refresh_names()
            else:
                with STATE.lock:
                    creds = dict(STATE.pending_creds or {})
                _login_worker(creds)
        finally:
            with STATE.lock:
                STATE.refreshing = False


# ---------------------------------------------------------------------------
# Sign-in / sign-out
# ---------------------------------------------------------------------------

def _login_worker(creds: dict) -> None:
    try:
        sess = club.ClubSession(CFG, log=logmsg, name_cache=NAME_CACHE)
        sess.start(creds["lcrac_user"], creds["lcrac_pass"])
        with STATE.lock:
            STATE.club = sess

        # League data needs no credentials (public app key - see leagues.py).
        try:
            STATE.shc = leagues.ShcClient(CFG, log=logmsg)
        except Exception as e:
            with STATE.lock:
                STATE.errors["shc"] = f"WAC+ client init failed: {e}"
            logmsg(f"WAC+ client init failed: {e}")

        with STATE.lock:
            STATE.message = "Loading today's schedule..."
        do_refresh()
        with STATE.lock:
            STATE.phase = "ready"
            STATE.message = ""
            STATE.pending_creds = None
        logmsg("dashboard ready")
    except Exception as e:
        logmsg(f"sign-in failed: {e}")
        rejected = "rejected" in str(e).lower()
        with STATE.lock:
            STATE.phase = "error"
            STATE.message = str(e) + (
                "" if rejected else " - retrying automatically every minute.")
            # Network-ish failures retry with the cached credentials; a
            # rejected password needs a human, so nothing is cached for it.
            STATE.pending_creds = None if rejected else creds
        sess = STATE.club
        STATE.club = STATE.shc = None
        if sess:
            try:
                sess.close()
            except Exception:
                pass


def handle_login(body: dict):
    with STATE.lock:
        if STATE.phase in ("signing_in", "ready"):
            return {"phase": STATE.phase}, 200
        user = (body.get("lcrac_user") or "").strip()
        pw = body.get("lcrac_pass") or ""
        if not user or not pw:
            return {"error": "club scheduler username and password are required"}, 400
        creds = {"lcrac_user": user, "lcrac_pass": pw}
        STATE.pending_creds = None
        STATE.phase = "signing_in"
        STATE.message = "Signing in to the club scheduler - this can take 10-30 seconds..."
        STATE.errors = {}
        STATE.board = None
    threading.Thread(target=_login_worker, args=(creds,), daemon=True).start()
    return {"phase": "signing_in"}, 202


def handle_logout() -> None:
    with STATE.lock:
        sess = STATE.club
        STATE.club = STATE.shc = None
        STATE.board = None
        STATE.boards = {}
        STATE.phase = "logged_out"
        STATE.message = ""
        STATE.errors = {}
        STATE.pending_creds = None
    if sess:
        try:
            sess.close()
        except Exception:
            pass
    logmsg("signed out - credentials cleared from memory")


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "WACCourtDash/1.2"

    def _send(self, code: int, ctype: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, "application/json; charset=utf-8",
                   json.dumps(obj, default=str).encode("utf-8"))

    def _serve_web(self, rel: str) -> None:
        rel = rel.replace("\\", "/").lstrip("/")
        full = os.path.normpath(os.path.join(WEB, rel))
        if not full.startswith(WEB + os.sep) or not os.path.isfile(full):
            self._send(404, "text/plain; charset=utf-8", b"not found")
            return
        ext = os.path.splitext(full)[1].lower()
        with open(full, "rb") as f:
            self._send(200, _TYPES.get(ext, "application/octet-stream"), f.read())

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            return self._serve_web("index.html")
        if path.startswith("/web/"):
            return self._serve_web(path[len("/web/"):])
        if path == "/api/status":
            with STATE.lock:
                return self._json(200, {
                    "phase": STATE.phase,
                    "message": STATE.message,
                    "last_refresh": STATE.last_refresh,
                    "errors": dict(STATE.errors),
                    "has_board": STATE.board is not None,
                    "sources": {"lcrac": bool(STATE.club), "shc": bool(STATE.shc)},
                })
        if path == "/api/board":
            return self._handle_board()
        self._send(404, "text/plain; charset=utf-8", b"not found")

    def _handle_board(self):
        """Board for a date: ?date=YYYY-MM-DD (default: today).

        Today is kept fresh by the refresh loop. Other days are fetched on
        demand in the background (the client shows a loading state): past
        days are immutable and served from cache forever; future days
        refetch at most every NON_TODAY_TTL seconds.
        """
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        arg = (qs.get("date") or [""])[0].strip()
        today = date.today()
        if arg:
            try:
                day = date.fromisoformat(arg)
            except ValueError:
                return self._json(400, {"error": "invalid date (use YYYY-MM-DD)"})
            if abs((day - today).days) > RANGE_DAYS:
                return self._json(400, {"error": f"date out of range (+/-{RANGE_DAYS} days)"})
        else:
            day = today
        iso = day.isoformat()
        with STATE.lock:
            if STATE.phase != "ready":
                return self._json(200, {"ready": False, "phase": STATE.phase,
                                        "board": None, "date": iso})
            entry = STATE.boards.get(iso)
            have = bool(entry and entry["board"])
            loading = bool(entry and entry["loading"])
            stale = False
            if have and iso != today.isoformat() and not loading and day > today:
                stale = time.time() - (entry.get("fetched") or 0) > NON_TODAY_TTL
            if not have and not loading:
                entry = _entry(iso)
                entry["loading"] = True
                threading.Thread(target=_day_worker, args=(day,), daemon=True).start()
                loading = True
            return self._json(200, {
                "ready": True, "phase": STATE.phase,
                "loading": loading,
                "board": entry["board"] if entry else None,
                "date": iso, "is_today": iso == today.isoformat(),
            })

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                body = {}
        except Exception:
            body = {}
        if path == "/api/login":
            obj, code = handle_login(body)
            return self._json(code, obj)
        if path == "/api/logout":
            handle_logout()
            return self._json(200, {"phase": "logged_out"})
        if path == "/api/refresh":
            with STATE.lock:
                if STATE.phase != "ready":
                    return self._json(409, {"error": "not signed in"})
            threading.Thread(target=do_refresh, daemon=True).start()
            return self._json(202, {"refreshing": True})
        self._send(404, "text/plain; charset=utf-8", b"not found")

    def log_message(self, *args, **kwargs):  # quiet - we log our own events
        pass


def main() -> None:
    host = CFG.get("host", "127.0.0.1")
    # Env override lets a second instance be tested without touching the
    # running dev instance (e.g. WAC_DASH_PORT=8766).
    port = int(os.environ.get("WAC_DASH_PORT") or CFG.get("port", 8765))
    srv = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=refresh_loop, daemon=True).start()
    logmsg(f"WAC court dashboard listening on http://{host}:{port} (read-only)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        handle_logout()
        srv.server_close()


if __name__ == "__main__":
    main()