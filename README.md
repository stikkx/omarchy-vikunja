# Vikunja Todos (stikkx.vikunja)

An Omarchy shell bar widget for [Vikunja](https://vikunja.io) and a
self-hosted [Macro](https://macro.com) workspace: see what is due,
quick-add daily todos, switch between projects, edit inline, and get
desktop notifications for due dates and reminders.

Each configured server has a `kind`: `vikunja` (default) or `macro`. Macro
servers are driven through their own REST API (`<server>/dss`) and map tasks
onto the same views; only tasks are supported for Macro so far
(no repeats, labels or Macro reminders).

- **Bar**: tasks glyph + badge (due today, or all open), urgent tint while
  anything is overdue. Left click toggles the panel, right click opens it
  with the quick-add field focused.
- **Views**: Today (due today + overdue), Week (next 7 days), All, or any
  project (nested projects indented). Ticking a task off hides it from the
  list right away.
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
- **Multiple instances**: configure several Vikunja servers; Today/Week/All
  merge their tasks (each row tagged with the server name), the project
  picker groups projects per server (plus a whole-server view), and one
  badge counts everything. Each server has its own token.

## Multiple servers

Open the panel → ⚙, pick the server **type** (Vikunja or Macro), enter a name
and URL, then paste that server's token. Or in `~/.config/omarchy/shell.json`:

```json
{
  "id": "stikkx.vikunja",
  "servers": [
    { "name": "Private", "url": "https://vikunja.lab.example" },
    { "name": "Qwellcode", "url": "https://macro.qwellco.de", "kind": "macro" },
    { "name": "Work", "url": "https://todo.work.example", "quickAddProjectId": 7 }
  ],
  "defaultServer": "Private"
}
```

`kind` is `vikunja` (default) or `macro`; everything else is shared. Quick add
goes to: the server/project you are viewing → the server that has the
`+Project` you typed (exact title beats prefix; ties go to the default server)
→ `defaultServer` (or the first server). Notifications and the daily digest
name the server. Moving a task between servers is not supported. The old
single `serverUrl` setting keeps working; saving from the panel migrates it to
`servers`.

### Macro servers

A `kind: "macro"` server is a self-hosted Macro workspace; the API is reached
under `<url>/dss` (same host, no separate gateway). Sign in with an API key
from **Settings → API Keys** (`mak_…`); bearer tokens also work. Tasks are
Macro documents with sub-type `task`:

- due date, priority (`!1`–`!5` → Low/Medium/High/Critical) and completion map
  onto Macro's system properties;
- quick-added tasks are assigned to you, and the views/notifications only show
  tasks assigned to you (both keyed off your API key via the auth service);
- the project picker and `+Project` match Macro **initiatives** (a task's
  "Project" in Macro), fetched read-only;
- not yet mapped: repeats, `*label`s and Macro reminders (Routines), so those
  parts of a quick-add are ignored on Macro.

## Install

```
omarchy plugin add https://github.com/stikkx/omarchy-vikunja --enable
```

Requires `python3` (stdlib only), `notify-send` (libnotify) for notifications
and, optionally, `secret-tool` (libsecret) to keep the token in the keyring.
Open the panel, add your server (Vikunja or Macro) and sign in (below).

## Sign in

Open the panel → **Create token** opens your server's token page (Vikunja:
Settings → API Tokens; Macro: Settings → API Keys). Create a token (for
Vikunja give it permissions for **projects**, **tasks** and **labels**),
paste it into the masked field and press Enter (later: ⚙ → **Change token**).
The panel hands it to the helper over stdin; it is verified and stored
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
| `servers` | `[]` | `[{name, url, kind?, quickAddProjectId?}]`, managed from the panel (`kind`: `vikunja`/`macro`) |
| `defaultServer` | *(empty)* | quick-add server outside project views (name or URL; empty = first) |
| `serverUrl` | *(empty)* | legacy single server, used when `servers` is empty |
| `refreshIntervalSec` | `120` | list refresh |
| `defaultView` | `today` | `today` / `week` / `all` |
| `quickAddProjectId` | `0` | first server's target in Today/Week/All (0 = Vikunja default project); per server: `quickAddProjectId` on the entry |
| `quickAddDueToday` | `true` | undated quick adds are due today |
| `defaultDueTime` | `17:00` | used when a date has no time |
| `notify` | `true` | |
| `notifyLeadMinutes` | `15` | |
| `digestTime` | `08:30` | empty = no digest |
| `badge` | `due` | `due` / `open` / `off` |

## Files

- `Panel.qml` — bar button + panel UI
- `Model.js` — filtering, sorting, labels
- `scripts/vikunja.py` — API backends (Vikunja + Macro), auth, quick-add
  parser, notifications (stdlib only; `python3 scripts/vikunja.py parse x "text"`
  to test parsing; append `--kind=macro` to any command for a Macro server)
- notification state: `~/.local/state/omarchy/vikunja/`

## Tests

```
python3 -m unittest discover -s tests
node tests/test_model.js
```

cover the quick-add parser (dates, times, priorities, labels, projects,
repeats), per-server file keys, the multi-server view/routing helpers, and the
Macro backend (auth headers, soup/property mapping, create/update).
