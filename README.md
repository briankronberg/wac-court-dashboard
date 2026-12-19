# WAC Lake Country Court Dashboard

A read-only display board for the WAC Lake Country front desk. It shows which
tennis courts are booked, by whom, and which are open — member bookings and
league matches on one screen, updated automatically through the day.

## Features

- Vertical time grid: time runs top to bottom, one column per court
- Member bookings show player names; league matches show the players and the
  league name
- Blocked time (lessons, programs, maintenance) and open slots are marked
- A current-time line, with scroll back and forth through the day
- Updates every 5 minutes, plus a manual Refresh button
- Table font size adjustable from 80% to 300% for viewing distance; the
  grid always fits the screen - no scrollbars at any size
- View length adjustable from 1 to 6 hours; the choice is remembered
- Step one day back or forward with the date control — past days are cached,
  the grid always shows which day it is on
- Full player names on every booking, looked up for everyone (not just your
  contacts), cached on the machine, and refreshed daily
- The header shows the current time and date; the **Now** button returns the
  grid to today
- Read-only by design — it never books, cancels or changes anything
- Runs entirely on the front-desk machine; sign-in credentials are held in
  memory only and never written to disk

## Requirements

- Windows 10 or 11
- Python 3.9 or later
- Microsoft Edge (included with Windows)
- A club-scheduler account, provided by the club

## Install

1. **Download the ZIP:**
   [wac-court-dashboard.zip](https://github.com/briankronberg/wac-court-dashboard/releases/latest/download/wac-court-dashboard.zip)
2. **Extract** it anywhere (e.g. `Documents\WAC Court Dashboard`).
3. **Double-click `start.bat`.**

That is the whole install. On the first run the dashboard sets itself up —
Python environment plus the single dependency (about a minute; internet is
needed once) — and puts a **WAC Court Dashboard** shortcut on the desktop.
Nothing else is installed, and nothing runs at boot.

## First run

1. Double-click **start.bat** (or the **WAC Court Dashboard** desktop
   shortcut it creates on first run) — the server starts (hidden) and the
   board opens maximized in Edge.
2. On the sign-in page, enter the club-scheduler username and password.
   Signing in takes about 10–30 seconds.
3. The board loads and keeps itself current all day. Your browser's password
   manager can save the sign-in — whether to use that on a club machine is
   the club's call.
4. At the end of the day press **Sign out** (or stop the server) — this
   clears the credentials from memory.

**Multiple monitors?** The board launches maximized. To have it reopen on
the monitor it was last used on, turn on **Settings → System → Display →
Multiple displays → Remember window locations based on monitor connection**
(one time, per Windows user).

## Uninstall

1. Close the board window.
2. Stop the dashboard: in Task Manager, end the **pythonw.exe** process
   (or restart the machine).
3. Delete this folder and the **WAC Court Dashboard** desktop shortcut.

## Configuration

`config.json` holds the courts shown, the update interval, and the default
view window. After editing it, restart the dashboard (close it and run
start.bat again).

| Key | Meaning |
|---|---|
| `port` | Server port (default 8765) |
| `refresh_minutes` | Update interval (default 5) |
| `day_start_min` / `day_end_min` | Club day, minutes from midnight (default 300 / 1380 = 5:00 AM / 11:00 PM) |
| `window` | Default view window and row height |
| `courts` | Columns shown, in order |