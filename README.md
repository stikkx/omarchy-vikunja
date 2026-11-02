# Vikunja Todos (stikkx.vikunja)

An Omarchy shell bar widget for [Vikunja](https://vikunja.io): see what is
due, quick-add daily todos, switch between projects, edit inline, and get
desktop notifications for due dates and reminders.

- **Bar**: tasks glyph + badge (due today, or all open), urgent tint while
  anything is overdue. Left click toggles the panel, right click opens it
  with the quick-add field focused.
- **Views**: Today (due today + overdue), Week (next 7 days), All, or any
  project (nested projects indented).
- **Quick add** with Vikunja-style magic:
  `Pay rent 01.11. 9:00 !4 *finance +Home every month`
  - dates: `today` `tomorrow` `fri` `next week` `in 2 hours` `25.10.`
    `2026-11-03`, plus German `heute` `morgen` `übermorgen` `am do`
  - time: `17:00`, `9am`, `@14`, `um 18 Uhr`
  - `!1`–`!5` priority, `*label` (created if missing), `+Project`
    (prefix match), `daily` / `every 2 days` / `weekly` / `every month`
  - no date given → due today at the default due time (configurable)
- **Edit** (`e` or click): title, due (same natural language), description,
  priority, project; Done/Reopen, Delete, Open in browser.
- **Notifications** (polled every minute, also while the panel is closed):
  due soon (lead time configurable), overdue, Vikunja reminders, and one
  daily digest. Actions: **Done**, **Snooze 1h**, **Open**. Repeating tasks
  are rescheduled by Vikunja when marked done.

## Install

```
omarchy plugin add https://github.com/stikkx/omarchy-vikunja --enable
```

Requires `python3` (stdlib only), `notify-send` (libnotify) for notifications
and, optionally, `secret-tool` (libsecret) to keep the token in the keyring.
Open the panel, enter your Vikunja server URL and sign in (below).

## Sign in

Open the panel → **Create token** opens your Vikunja's API-token page.
Create a token (Settings → API Tokens) with permissions for **projects**,
**tasks** and **labels**, paste it into the masked field and press Enter
(later: ⚙ → **Change token**). The panel hands it to the helper over stdin;
it is verified against `/user` and stored
in the Secret Service keyring (`secret-tool`, service `omarchy-vikunja`), with
a `0600` file under `~/.config/omarchy/vikunja/` as fallback. The token never
enters `shell.json`, QML or a process's argv.

## Keys (panel focused)

| Key | Action |
|-----|--------|
| `j` / `k` | move |
| `space` / `enter` | toggle done |
| `e` | edit |
| `x` `x` | delete (press twice) |
| `a` `n` `/` `Tab` | focus quick add |
| `h` / `l`, `1` `2` `3` | switch view |
| `o` | open task in browser |
| `r` | refresh |
| `Esc` | close editor / panel |

Hotkey example (`~/.config/hypr/bindings.lua`):

```lua
o.bind("SUPER + SHIFT + T", "Todos", "omarchy-shell stikkx.vikunja quickAdd")
```

IPC: `omarchy-shell stikkx.vikunja toggle|refresh|quickAdd`,
`omarchy-shell stikkx.vikunja add "Call mom tomorrow 18:00"`.

## Settings

Edit in Omarchy settings or the widget's entry in `~/.config/omarchy/shell.json`:

| Key | Default | |
|-----|---------|-|
| `serverUrl` | *(empty)* | your Vikunja instance, e.g. `https://vikunja.example.org` |
| `refreshIntervalSec` | `120` | list refresh |
| `defaultView` | `today` | `today` / `week` / `all` |
| `quickAddProjectId` | `0` | target in Today/Week/All (0 = Vikunja default project) |
| `quickAddDueToday` | `true` | undated quick adds are due today |
| `defaultDueTime` | `17:00` | used when a date has no time |
| `notify` | `true` | |
| `notifyLeadMinutes` | `15` | |
| `digestTime` | `08:30` | empty = no digest |
| `badge` | `due` | `due` / `open` / `off` |

## Files

- `Panel.qml` — bar button + panel UI
- `Model.js` — filtering, sorting, labels
- `scripts/vikunja.py` — API, auth, quick-add parser, notifications
  (stdlib only; `python3 scripts/vikunja.py parse x "text"` to test parsing)
- notification state: `~/.local/state/omarchy/vikunja/`

## Tests

```
python3 -m unittest discover -s tests
```

covers the quick-add parser (dates, times, priorities, labels, projects,
repeats).
