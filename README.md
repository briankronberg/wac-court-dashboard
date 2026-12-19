# WAC Lake Country Court Dashboard

A read-only display board for the WAC Lake Country front desk. It shows which
tennis courts are booked, by whom, and which are open — member bookings and
league matches on one screen, updated automatically through the day.

## Features

- Vertical time grid: time runs top to bottom, one column per court
- Member bookings show full player names; league matches show the players
  and the league name
- Blocked time (lessons, programs, maintenance) and open slots are marked
- A current-time line, with controls to scroll back and forth through the day
- Step one day back or forward; the grid always shows which day it is on
- The header shows the current time and date; the **Now** button returns the
  grid to today
- Updates every 5 minutes, plus a manual Refresh button
- Table font size adjustable from 80% to 300% for viewing distance; the
  grid always fits the screen — no scrollbars at any size
- View length adjustable from 1 to 6 hours; the choice is remembered
- Read-only by design — it never books, cancels or changes anything
- Runs entirely on the front-desk machine; sign-in credentials are held in
  memory only and never written to disk

## Required components

- Windows 10 or 11
- Python 3.9 or later
- Microsoft Edge (included with Windows; used for the club-scheduler sign-in)
- A club-scheduler account, provided by the club

On the first run of `start.bat` the dashboard installs, locally inside the
extracted folder, a Python virtual environment with its single dependency
(Playwright) and a **WAC Court Dashboard** desktop shortcut. Nothing else is
installed, nothing runs at boot, and no browser download is needed — system
Edge is used, and a bundled Chromium is downloaded only if Edge is missing.

## Install

1. **Download the ZIP:**
   [wac-court-dashboard.zip](https://github.com/briankronberg/wac-court-dashboard/releases/latest/download/wac-court-dashboard.zip)
2. **Extract** it anywhere (e.g. `Documents\WAC Court Dashboard`).
3. **Double-click `start.bat`.**

That is the whole install. The first run sets itself up (about a minute;
internet is needed once) and opens the board maximized in Edge.

## Usage

1. On the sign-in page, enter the club-scheduler username and password.
   Signing in takes about 10–30 seconds. Your browser's password manager can
   save the sign-in — whether to use that on a club machine is the club's
   call.
2. Each morning, double-click **start.bat** (or the desktop shortcut) and
   sign in. The board loads and keeps itself current all day.
3. Controls:
   - **◀ / ▶** step the grid one day at a time (up to one year in either
     direction). The day label is bold and underlined when the grid is not
     on today; other days load on first view and are cached afterwards.
   - **Now** returns the grid to today's date and time.
   - **Earlier / Later** shift the visible window by one hour.
   - **View − / +** sets how much of the day the table shows (1–6 hours).
   - **Font Size − / +** enlarges the table text (80–300%) without changing
     the layout.
   - **Refresh** forces an immediate update.
   - **Sign out** clears the credentials from memory.
4. A red banner appears at the bottom only when the board data is more than
   15 minutes stale. The server retries every minute on its own and the
   banner clears by itself; routine source hiccups never show it.
5. **Multiple monitors?** The board launches maximized. To have it reopen on
   the monitor it was last used on, turn on **Settings → System → Display →
   Multiple displays → Remember window locations based on monitor
   connection** (one time, per Windows user).

## Uninstall

1. Close the board window.
2. Stop the dashboard: in Task Manager, end the **pythonw.exe** process
   (or restart the machine).
3. Delete this folder and the **WAC Court Dashboard** desktop shortcut.