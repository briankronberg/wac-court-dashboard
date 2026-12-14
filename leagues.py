"""WAC+ (Smart Health Clubs) league client for the WAC front-desk dashboard.

Plain HTTPS/JSON - no browser needed. The client walks the club's league
feed (competitions -> cohorts -> sessions -> pairings) and is READ-ONLY:
only GETs, never any mutations.

No login is required: the whole chain works with the club app's public key,
so the dashboard needs no WAC+ credentials and stores nothing.

Notes that matter:
  * Session datetimes are Central time with a misleading "Z" suffix; they
    are parsed as Central local.
  * A full day's refresh is well inside the 5-minute refresh budget.
"""
from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from datetime import date, datetime

# Public app key from the club's own web app bundle - not a secret; the
# server rejects every request without it. Kept plainly in source: it is
# public, and base64 would obfuscate nothing.
_BASIC = ("Basic " + base64.b64encode(("SHC" + ":" + "abcd1234").encode("ascii")).decode("ascii"))


class LeagueError(Exception):
    """Sign-in / API failure. Messages are safe to show."""


def _parse_local(dt_str) -> datetime | None:
    """'<date>T20:00:00.000Z' -> Central-local naive datetime (fake Z)."""
    try:
        return datetime.strptime(str(dt_str)[:19], "%Y-%m-%dT%H:%M:%S")
    except Exception:
        return None


def _mins(dt: datetime | None):
    return dt.hour * 60 + dt.minute if dt else None


class ShcClient:
    """Read-only league client. No login: the whole chain works with the
    club's public app key."""

    def __init__(self, cfg: dict, log=print):
        self.cfg = cfg["shc"]
        self.log = log

    # ---- transport ---------------------------------------------------------

    def _req(self, method: str, path: str, body=None, timeout: int = 30):
        headers = {
            "Authorization": _BASIC,
            "X-Device": "angular",
            "X-Device-Api-Version": "84",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (WAC court dashboard)",
        }
        data = json.dumps(body).encode("utf-8") if body is not None else None
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.cfg["base_url"] + path, data=data,
                                     headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            raw = ""
            try:
                raw = e.read().decode("utf-8", "replace")
            except Exception:
                pass
            msg = ""
            try:
                j = json.loads(raw)
                msg = j.get("message") or j.get("Message") or ""
            except Exception:
                pass
            raise LeagueError(f"HTTP {e.code}" + (f": {str(msg)[:120]}" if msg else "")) from None
        except LeagueError:
            raise
        except Exception as e:
            raise LeagueError(f"request failed: {e}") from None

    def _get(self, path: str):
        return self._req("GET", path)

    # ---- data -----------------------------------------------------------------

    @staticmethod
    def _comps_list(resp):
        """The competitions list may be a bare list or wrapped in a dict."""
        if isinstance(resp, list):
            return [c for c in resp if isinstance(c, dict)]
        if isinstance(resp, dict):
            for v in resp.values():
                if (isinstance(v, list) and v and isinstance(v[0], dict)
                        and "ClassId" in v[0]):
                    return v
        return []

    @staticmethod
    def _iter_cohorts(detail):
        """Competition detail carries Cohorts[] (defensive about shape)."""
        if isinstance(detail, dict):
            coh = detail.get("Cohorts")
            if isinstance(coh, list) and coh:
                for c in coh:
                    if isinstance(c, dict):
                        yield c
            elif detail.get("CohortSessions") is not None:
                yield detail
        elif isinstance(detail, list):
            for c in detail:
                if isinstance(c, dict):
                    yield c

    def fetch_today(self, today: date | None = None):
        """All league matches for `today` (default: now), with pairings + courts."""
        today = today or date.today()
        fc = self.cfg["fitness_center_id"]
        dept = self.cfg["department"]
        resp = self._get(
            f"/v2/fitnesscenter/{fc}/department/{dept}/competitions"
            f"?fitnessCenter={fc}&department={dept}&skip=0")
        matches = []
        for comp in self._comps_list(resp):
            cid = comp.get("ClassId")
            if not cid:
                continue
            try:
                detail = self._get(f"/v2/competitions/{cid}?fitnessCenterId={fc}&department={dept}")
            except LeagueError as e:
                self.log(f"WAC+: competition {cid} detail failed ({e})")
                continue
            for coh in self._iter_cohorts(detail):
                league = (coh.get("CohortTitle") or coh.get("CohortName")
                          or coh.get("Name") or comp.get("Description") or "").strip()
                for sess in (coh.get("CohortSessions") or []):
                    if not isinstance(sess, dict):
                        continue
                    start = _parse_local(sess.get("SessionStartDateTime"))
                    end = _parse_local(sess.get("SessionEndDateTime"))
                    if not start or start.date() != today:
                        continue
                    cal = sess.get("CalendarEventId")
                    desc = court = None
                    dur = None
                    if cal:
                        try:
                            er = self._get(
                                f"/v2/fitnesscenter/{fc}/department/{dept}/calendar/{cal}"
                                f"?calendarEventType=in-person")
                            events = (er.get("events") or er.get("Events")
                                      or (er if isinstance(er, list) else []))
                            if events and isinstance(events[0], dict):
                                ev = events[0]
                                desc = ev.get("EventDescription")
                                court = ev.get("LayoutItemId")
                                dur = ev.get("Duration")
                        except LeagueError as e:
                            self.log(f"WAC+: event {cal} detail failed ({e})")
                        time.sleep(0.15)  # polite pacing (skill guidance)
                    start_min = _mins(start)
                    end_min = _mins(end)
                    if end_min is None and start_min is not None:
                        end_min = start_min + (dur or 90)
                    matches.append({
                        "court_code": court,
                        "start_min": start_min,
                        "end_min": end_min,
                        "desc": desc or "",
                        "league": league,
                    })
        return matches