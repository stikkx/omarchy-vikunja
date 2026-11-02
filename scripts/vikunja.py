#!/usr/bin/env python3
"""Vikunja helper for the stikkx.vikunja bar widget.

Every subcommand prints exactly one JSON object on stdout:
    {"ok": true, ...}  or  {"ok": false, "error": "..."}
and exits 0, so the QML side only has to parse stdout. Mutating commands
read their payload as one JSON line from stdin (no task text in argv).

The API token never lives in shell.json or argv: it is stored in the
Secret Service keyring (secret-tool) with a 0600 file fallback under
~/.config/omarchy/vikunja/.

Subcommands:
    login <server>      interactive (run in a terminal): store an API token
    set-token <server>  stdin {token}: verify + store (used by the panel)
    logout <server>     forget the stored token
    status <server>     is a token stored / valid?
    sync <server>       projects + all open tasks in one call
    add <server>        stdin {text, project_id, default_due}  quick-add
    update <server>     stdin {id, ...fields, due_text?}       merge + save
    delete <server>     stdin {id}
    notify <server>     stdin {lead_minutes, digest_time}      due/reminder notifications
"""

import datetime as dt
import fcntl
import getpass
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

SERVICE = "omarchy-vikunja"
HOME = os.path.expanduser("~")
CONF_DIR = os.path.join(HOME, ".config", "omarchy", "vikunja")
STATE_DIR = os.path.join(HOME, ".local", "state", "omarchy", "vikunja")
NULL_DATE = "0001-01-01T00:00:00Z"
TIMEOUT = 15
ICON = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "icon.svg")


# ------------------------------------------------------------------ output ---

def out(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def fail(msg):
    out({"ok": False, "error": str(msg)})
    sys.exit(0)


def read_payload():
    line = sys.stdin.readline()
    if not line.strip():
        return {}
    try:
        return json.loads(line)
    except ValueError:
        fail("invalid JSON payload")


def norm_server(server):
    s = (server or "").strip().rstrip("/")
    if not s:
        fail("no server URL configured")
    if not re.match(r"^https?://", s):
        s = "https://" + s
    return s


# ------------------------------------------------------------------- token ---

def _token_file(server):
    host = urllib.parse.urlparse(server).netloc.replace(":", "_") or "default"
    return os.path.join(CONF_DIR, "token-" + host)


def load_token(server):
    try:
        r = subprocess.run(
            ["secret-tool", "lookup", "service", SERVICE, "server", server],
            capture_output=True, text=True, timeout=10)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        with open(_token_file(server)) as f:
            return f.read().strip() or None
    except OSError:
        return None


def store_token(server, token):
    try:
        r = subprocess.run(
            ["secret-tool", "store", "--label", "Vikunja API token (" + server + ")",
             "service", SERVICE, "server", server],
            input=token, text=True, capture_output=True, timeout=30)
        if r.returncode == 0:
            return "keyring"
    except (OSError, subprocess.TimeoutExpired):
        pass
    os.makedirs(CONF_DIR, mode=0o700, exist_ok=True)
    path = _token_file(server)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token)
    return "file"


def clear_token(server):
    try:
        subprocess.run(["secret-tool", "clear", "service", SERVICE, "server", server],
                       capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        os.unlink(_token_file(server))
    except OSError:
        pass


# --------------------------------------------------------------------- api ---

class ApiError(Exception):
    def __init__(self, msg, status=0):
        super().__init__(msg)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # urllib would replay the Authorization header to the redirect target;
    # refuse redirects so the token only ever reaches the configured server.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ApiError("server redirected to %s — check the Vikunja URL" % newurl, code)


_opener = urllib.request.build_opener(_NoRedirect)


class Api:
    def __init__(self, server, token=None):
        self.server = server
        self.base = server + "/api/v1"
        self.token = token if token is not None else load_token(server)
        if not self.token:
            raise ApiError("not signed in", 401)

    def call(self, method, path, body=None, query=None):
        url = self.base + path
        if query:
            url += "?" + urllib.parse.urlencode(query, doseq=True)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", "Bearer " + self.token)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with _opener.open(req, timeout=TIMEOUT) as resp:
                raw = resp.read()
                pages = resp.headers.get("x-pagination-total-pages")
        except urllib.error.HTTPError as e:
            msg = "HTTP %d" % e.code
            try:
                msg = json.loads(e.read()).get("message") or msg
            except Exception:
                pass
            if e.code in (401, 403):
                msg = "token rejected (%s) — sign in again" % msg
            raise ApiError(msg, e.code)
        except urllib.error.URLError as e:
            raise ApiError("cannot reach %s (%s)" % (self.server, e.reason))
        except TimeoutError:
            raise ApiError("request to %s timed out" % self.server)
        result = json.loads(raw) if raw else None
        return result, int(pages) if pages and pages.isdigit() else 1

    def get_all(self, path, query=None):
        q = dict(query or {})
        q["per_page"] = 50
        items, page = [], 1
        while True:
            q["page"] = page
            res, pages = self.call("GET", path, query=q)
            items.extend(res or [])
            if page >= pages or not res:
                return items
            page += 1


# ------------------------------------------------------------------- dates ---

def now_local():
    return dt.datetime.now().astimezone()


def parse_iso(s):
    if not s or s.startswith("0001-"):
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return None


def to_iso(d):
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if d else NULL_DATE


def parse_hhmm(s, fallback=(17, 0)):
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", s or "")
    if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
        return int(m.group(1)), int(m.group(2))
    return fallback


WEEKDAYS = {
    "mon": 0, "monday": 0, "montag": 0, "mo": 0,
    "tue": 1, "tuesday": 1, "dienstag": 1, "di": 1,
    "wed": 2, "wednesday": 2, "mittwoch": 2, "mi": 2,
    "thu": 3, "thursday": 3, "donnerstag": 3, "do": 3,
    "fri": 4, "friday": 4, "freitag": 4, "fr": 4,
    "sat": 5, "saturday": 5, "samstag": 5, "sa": 5,
    "sun": 6, "sunday": 6, "sonntag": 6, "so": 6,
}
DAY_WORDS = {
    "today": 0, "heute": 0, "tod": 0,
    "tomorrow": 1, "morgen": 1, "tom": 1,
    "übermorgen": 2, "uebermorgen": 2,
}
UNIT_SECONDS = {
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hour": 3600, "hours": 3600, "std": 3600,
    "d": 86400, "day": 86400, "days": 86400, "tag": 86400, "tage": 86400,
    "w": 604800, "week": 604800, "weeks": 604800, "woche": 604800, "wochen": 604800,
}
# Weekday names that are also common words only count with an explicit
# "on"/"am" prefix or when they are the whole token list's date.
AMBIGUOUS_DAYS = {"do", "so", "mi", "di", "mo", "fr", "sa"}

TIME_RE = r"(?:@\s*)?(\d{1,2})(?::(\d{2}))?\s*(am|pm|uhr)?"


def _time_from(m_h, m_m, ampm):
    h = int(m_h)
    mi = int(m_m) if m_m else 0
    if ampm == "pm" and h < 12:
        h += 12
    if ampm == "am" and h == 12:
        h = 0
    if h > 23 or mi > 59:
        return None
    return h, mi


def parse_date_text(text, default_time=(17, 0)):
    """Find the first natural-language date in text.

    Returns (datetime_or_None, remaining_text). Recognises today/tomorrow
    (+German), weekdays, "next week", "in 3 days", "25.10.", "25.10.2026",
    "2026-10-25", optionally followed by a time "17:00" / "9am" / "@14".
    A bare time ("17:00") means today (or tomorrow if already past).
    """
    now = now_local()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    s = text
    date = None
    span = None
    explicit_time = None
    relative = None

    patterns = [
        (r"\bin\s+(\d+)\s*(" + "|".join(sorted(UNIT_SECONDS, key=len, reverse=True)) + r")\b", "rel"),
        (r"\bnext\s+week\b|\bnächste\s+woche\b", "nextweek"),
        (r"\b(\d{4})-(\d{2})-(\d{2})\b", "iso"),
        (r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})?", "de"),
        (r"(?<!\S)(" + "|".join(sorted(DAY_WORDS, key=len, reverse=True)) + r")\b", "word"),
        (r"(?:\b(?:on|am|next|nächsten|naechsten)\s+)?\b(" + "|".join(sorted(WEEKDAYS, key=len, reverse=True)) + r")\b", "wd"),
    ]
    for pat, kind in patterns:
        for m in re.finditer(pat, s, re.IGNORECASE):
            if kind == "wd":
                name = m.group(1).lower()
                prefixed = m.group(0).lower() != name
                if name in AMBIGUOUS_DAYS and not prefixed:
                    continue
                delta = (WEEKDAYS[name] - today.weekday()) % 7 or 7
                date = today + dt.timedelta(days=delta)
            elif kind == "word":
                date = today + dt.timedelta(days=DAY_WORDS[m.group(1).lower()])
            elif kind == "nextweek":
                date = today + dt.timedelta(days=(7 - today.weekday()))
            elif kind == "iso":
                try:
                    date = today.replace(year=int(m.group(1)), month=int(m.group(2)), day=int(m.group(3)))
                except ValueError:
                    continue
            elif kind == "de":
                try:
                    y = int(m.group(3)) if m.group(3) else today.year
                    date = today.replace(year=y, month=int(m.group(2)), day=int(m.group(1)))
                    if not m.group(3) and date < today:
                        date = date.replace(year=y + 1)
                except ValueError:
                    continue
            elif kind == "rel":
                secs = int(m.group(1)) * UNIT_SECONDS[m.group(2).lower()]
                relative = now + dt.timedelta(seconds=secs)
            span = m.span()
            break
        if span:
            break

    if relative is not None:
        rest = (s[:span[0]] + " " + s[span[1]:])
        return relative.replace(second=0, microsecond=0), _squash(rest)

    # Time right after the date (or anywhere, when no date was found).
    if span:
        tm = re.match(r"\s*(?:at\s+|um\s+)?" + TIME_RE + r"(?=\s|$)", s[span[1]:], re.IGNORECASE)
        if tm and (tm.group(2) or tm.group(3) or "@" in tm.group(0) or re.match(r"\s*(at|um)\s", tm.group(0), re.I)):
            t = _time_from(tm.group(1), tm.group(2), (tm.group(3) or "").lower())
            if t:
                explicit_time = t
                span = (span[0], span[1] + tm.end())
    else:
        tm = re.search(r"(?:(?<=\s)|^)(?:(?:at|um)\s+)?(?:@\s*)?(?:(\d{1,2}):(\d{2})\s*(am|pm|uhr)?|(?<=@)(\d{1,2})|(\d{1,2})\s*(am|pm|uhr))(?=\s|$)", s, re.IGNORECASE)
        if tm:
            if tm.group(1):
                t = _time_from(tm.group(1), tm.group(2), (tm.group(3) or "").lower())
            elif tm.group(4):
                t = _time_from(tm.group(4), None, "")
            else:
                t = _time_from(tm.group(5), None, tm.group(6).lower())
            if t:
                explicit_time = t
                date = today
                span = tm.span()
                if today.replace(hour=t[0], minute=t[1]) <= now:
                    date = today + dt.timedelta(days=1)

    if date is None:
        return None, text
    h, mi = explicit_time or default_time
    date = date.replace(hour=h, minute=mi)
    rest = s[:span[0]] + " " + s[span[1]:]
    return date, _squash(rest)


def _squash(s):
    return re.sub(r"\s{2,}", " ", s).strip()


REPEAT_RE = re.compile(
    r"\b(?:every\s+(day|week|month|year|(\d+)\s+(days|weeks))|(daily|weekly|monthly|yearly)|täglich|taeglich|wöchentlich|monatlich)\b",
    re.IGNORECASE)


def parse_repeat(text):
    """Return (repeat_after_seconds, repeat_mode, remaining_text)."""
    m = REPEAT_RE.search(text)
    if not m:
        return 0, 0, text
    word = (m.group(1) or m.group(4) or m.group(0)).lower()
    rest = _squash(text[:m.start()] + " " + text[m.end():])
    if m.group(2):
        n = int(m.group(2))
        unit = 86400 if m.group(3).lower().startswith("day") else 604800
        return n * unit, 0, rest
    if word in ("day", "daily", "täglich", "taeglich"):
        return 86400, 0, rest
    if word in ("week", "weekly", "wöchentlich"):
        return 604800, 0, rest
    if word in ("month", "monthly", "monatlich"):
        return 0, 1, rest  # repeat_mode 1 = monthly from current date
    return 365 * 86400, 0, rest


def parse_quick_add(text, projects, default_time):
    """Vikunja-style quick-add magic: !prio +project *label dates repeats."""
    s = " " + text.strip() + " "
    priority = 0
    m = re.search(r"(?<=\s)!([1-5])(?=\s)", s)
    if m:
        priority = int(m.group(1))
        s = s[:m.start()] + s[m.end():]

    project_id = None
    m = re.search(r'(?<=\s)\+(?:"([^"]+)"|(\S+))', s)
    if m:
        name = (m.group(1) or m.group(2)).lower()
        exact = [p for p in projects if p["title"].lower() == name]
        prefix = [p for p in projects if p["title"].lower().startswith(name)]
        hit = exact or prefix
        if hit:
            project_id = hit[0]["id"]
            s = s[:m.start()] + s[m.end():]

    labels = []
    for m in list(re.finditer(r'(?<=\s)\*(?:"([^"]+)"|(\S+))', s))[::-1]:
        labels.insert(0, m.group(1) or m.group(2))
        s = s[:m.start()] + s[m.end():]

    repeat_after, repeat_mode, s = parse_repeat(s)
    due, s = parse_date_text(s, default_time)
    return {
        "title": _squash(s),
        "priority": priority,
        "project_id": project_id,
        "labels": labels,
        "due": due,
        "repeat_after": repeat_after,
        "repeat_mode": repeat_mode,
    }


# ------------------------------------------------------------------ models ---

def slim_project(p):
    return {
        "id": p.get("id"),
        "title": p.get("title") or "",
        "parent_project_id": p.get("parent_project_id") or 0,
        "hex_color": p.get("hex_color") or "",
        "is_archived": bool(p.get("is_archived")),
        "is_favorite": bool(p.get("is_favorite")),
        "position": p.get("position") or 0,
    }


def slim_task(t):
    due = parse_iso(t.get("due_date"))
    reminders = []
    for r in t.get("reminders") or []:
        rd = parse_iso(r.get("reminder"))
        if rd:
            reminders.append(rd.isoformat())
    return {
        "id": t.get("id"),
        "title": t.get("title") or "",
        "description": t.get("description") or "",
        "done": bool(t.get("done")),
        "due": due.isoformat() if due else "",
        "priority": t.get("priority") or 0,
        "project_id": t.get("project_id") or 0,
        "repeat_after": t.get("repeat_after") or 0,
        "repeat_mode": t.get("repeat_mode") or 0,
        "percent_done": t.get("percent_done") or 0,
        "identifier": t.get("identifier") or "",
        "is_favorite": bool(t.get("is_favorite")),
        "labels": [{"id": l.get("id"), "title": l.get("title") or "", "hex_color": l.get("hex_color") or ""}
                   for l in (t.get("labels") or [])],
        "reminders": reminders,
    }


def fetch_projects(api):
    projects = [slim_project(p) for p in api.get_all("/projects") if p.get("id", 0) > 0]
    return [p for p in projects if not p["is_archived"]]


def fetch_open_tasks(api):
    tasks = api.get_all("/tasks", {"filter": "done = false", "sort_by": ["due_date", "id"],
                                    "order_by": ["asc", "asc"]})
    return [slim_task(t) for t in tasks]


def default_project_id(api):
    try:
        user, _ = api.call("GET", "/user")
        return (user.get("settings") or {}).get("default_project_id") or 0
    except ApiError:
        return 0


def attach_labels(api, task_id, names):
    if not names:
        return
    for name in names:
        found, _ = api.call("GET", "/labels", query={"s": name, "per_page": 50})
        label = next((l for l in (found or []) if l.get("title", "").lower() == name.lower()), None)
        if label is None:
            label, _ = api.call("PUT", "/labels", {"title": name})
        try:
            api.call("PUT", "/tasks/%d/labels" % task_id, {"label_id": label["id"]})
        except ApiError as e:
            if e.status != 400:  # already attached
                raise


# --------------------------------------------------------------- commands ---

def cmd_login(server):
    print("Vikunja: " + server)
    print("Create an API token in Vikunja → Settings → API Tokens with permissions")
    print("for projects (read_all) and tasks + labels (all), then paste it here.")
    print("Opening the token page in your browser…\n")
    try:
        subprocess.Popen(["xdg-open", server + "/user/settings/api-tokens"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass
    token = getpass.getpass("API token (input hidden): ").strip()
    if not token:
        print("No token entered.")
        return 1
    try:
        user, _ = Api(server, token).call("GET", "/user")
    except ApiError as e:
        print("Token check failed: %s" % e)
        input("\nPress Enter to close…")
        return 1
    where = store_token(server, token)
    print("\nSigned in as %s — token stored in %s." % (user.get("username", "?"),
          "the GNOME keyring" if where == "keyring" else _token_file(server) + " (0600)"))
    subprocess.run(["omarchy-shell", "-q", "stikkx.vikunja", "refresh"], capture_output=True)
    input("\nPress Enter to close…")
    return 0


def cmd_set_token(server):
    """stdin {token}: verify against /user, then store. Used by the panel."""
    token = (read_payload().get("token") or "").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if not token:
        fail("paste a token first")
    try:
        user, _ = Api(server, token).call("GET", "/user")
    except ApiError as e:
        fail("token check failed: %s" % e)
    where = store_token(server, token)
    out({"ok": True, "username": user.get("username", ""), "storedIn": where})


def cmd_status(server):
    token = load_token(server)
    if not token:
        out({"ok": True, "signedIn": False})
        return
    try:
        user, _ = Api(server, token).call("GET", "/user")
        out({"ok": True, "signedIn": True, "username": user.get("username", ""),
             "name": user.get("name", "")})
    except ApiError as e:
        out({"ok": True, "signedIn": e.status not in (401, 403), "error": str(e)})


def cmd_sync(api):
    projects = fetch_projects(api)
    tasks = fetch_open_tasks(api)
    out({"ok": True, "projects": projects, "tasks": tasks,
         "defaultProjectId": default_project_id(api), "fetchedAt": now_local().isoformat()})


def cmd_add(api, p):
    text = (p.get("text") or "").strip()
    if not text:
        fail("empty task")
    projects = fetch_projects(api)
    parsed = parse_quick_add(text, projects, parse_hhmm(p.get("default_time")))
    if not parsed["title"]:
        fail("task title is empty after parsing")
    project_id = parsed["project_id"] or int(p.get("project_id") or 0) or default_project_id(api)
    if not project_id and projects:
        project_id = projects[0]["id"]
    if not project_id:
        fail("no project to add the task to")
    due = parsed["due"]
    if due is None and (p.get("default_due") == "today" or parsed["repeat_after"] or parsed["repeat_mode"]):
        h, mi = parse_hhmm(p.get("default_time"))
        due = now_local().replace(hour=h, minute=mi, second=0, microsecond=0)
        if due <= now_local():
            due = due.replace(hour=23, minute=59)
    body = {
        "title": parsed["title"],
        "priority": parsed["priority"],
        "due_date": to_iso(due),
        "repeat_after": parsed["repeat_after"],
        "repeat_mode": parsed["repeat_mode"],
    }
    task, _ = api.call("PUT", "/projects/%d/tasks" % project_id, body)
    attach_labels(api, task["id"], parsed["labels"])
    if parsed["labels"]:
        task, _ = api.call("GET", "/tasks/%d" % task["id"])
    out({"ok": True, "task": slim_task(task)})


EDITABLE = ("title", "description", "done", "priority", "project_id", "is_favorite", "percent_done")


def cmd_update(api, p):
    task_id = int(p.get("id") or 0)
    if not task_id:
        fail("missing task id")
    # Vikunja's update replaces the whole task, so fetch, merge, post back.
    task, _ = api.call("GET", "/tasks/%d" % task_id)
    for k in EDITABLE:
        if k in p:
            task[k] = p[k]
    if "due_text" in p:
        txt = (p.get("due_text") or "").strip()
        if txt == "" or txt.lower() in ("none", "no", "-", "clear"):
            task["due_date"] = NULL_DATE
        else:
            due, rest = parse_date_text(txt, parse_hhmm(p.get("default_time")))
            if due is None:
                fail("could not understand due date '%s'" % txt)
            task["due_date"] = to_iso(due)
    if "due" in p:
        task["due_date"] = to_iso(parse_iso(p["due"])) if p["due"] else NULL_DATE
    saved, _ = api.call("POST", "/tasks/%d" % task_id, task)
    out({"ok": True, "task": slim_task(saved)})


def cmd_delete(api, p):
    task_id = int(p.get("id") or 0)
    if not task_id:
        fail("missing task id")
    api.call("DELETE", "/tasks/%d" % task_id)
    out({"ok": True, "id": task_id})


# ---------------------------------------------------------- notifications ---

def state_file(server):
    host = urllib.parse.urlparse(server).netloc.replace(":", "_") or "default"
    return os.path.join(STATE_DIR, "notified-" + host + ".json")


class State:
    """notified.json guarded by an flock; shared with notification children."""

    def __init__(self, server):
        self.path = state_file(server)

    def __enter__(self):
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        self.lock = open(self.path + ".lock", "w")
        fcntl.flock(self.lock, fcntl.LOCK_EX)
        try:
            with open(self.path) as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}
        self.data.setdefault("sent", {})
        self.data.setdefault("snooze", {})
        return self

    def __exit__(self, *exc):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.data, f)
        os.replace(tmp, self.path)
        fcntl.flock(self.lock, fcntl.LOCK_UN)
        self.lock.close()


def human_delta(target, now):
    secs = int((target - now).total_seconds())
    past = secs < 0
    secs = abs(secs)
    if secs < 90:
        txt = "now" if not past else "just now"
        return txt
    if secs < 3600:
        v = "%d min" % round(secs / 60)
    elif secs < 86400:
        v = "%d h" % round(secs / 3600)
    else:
        v = "%d d" % round(secs / 86400)
    return ("overdue by " + v) if past else ("in " + v)


def spawn_notification(server, task, summary, body, urgency, key):
    child = json.dumps({"task_id": task["id"], "summary": summary, "body": body,
                        "urgency": urgency, "key": key})
    subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), "_notify-one", server, child],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def cmd_notify(api, p):
    lead = max(0, int(p.get("lead_minutes") or 0))
    now = now_local()
    tasks = fetch_open_tasks(api)
    projects = {pr["id"]: pr["title"] for pr in fetch_projects(api)}
    fired = 0
    with State(api.server) as st:
        sent, snooze = st.data["sent"], st.data["snooze"]
        for t in tasks:
            events = []
            due = parse_iso(t["due"])
            if due:
                # Due soon / just became due; ignore things overdue for >12h
                # (those go into the daily digest instead of spamming).
                if due - dt.timedelta(minutes=lead) <= now and due > now - dt.timedelta(hours=12):
                    events.append(("due:" + t["due"], due))
            for r in t["reminders"]:
                rd = parse_iso(r)
                if rd and rd <= now and rd > now - dt.timedelta(hours=12):
                    events.append(("rem:" + r, rd))
            for suffix, when in events:
                key = "%d:%s" % (t["id"], suffix)
                if key in sent and key not in snooze:
                    continue
                if key in snooze and snooze[key] > now.timestamp():
                    continue
                snooze.pop(key, None)
                sent[key] = now.timestamp()
                proj = projects.get(t["project_id"], "")
                if suffix.startswith("rem:"):
                    summary = "Reminder: " + t["title"]
                    body = "Due " + human_delta(due, now) if due else "Reminder"
                else:
                    summary = ("Overdue: " if due <= now else "Due ") + t["title"]
                    body = human_delta(due, now).capitalize() + " · " + due.strftime("%a %H:%M")
                if proj:
                    body += " · " + proj
                urgency = "critical" if (due and due <= now) or t["priority"] >= 4 else "normal"
                spawn_notification(api.server, t, summary, body, urgency, key)
                fired += 1

        digest = None
        dh, dm = parse_hhmm(p.get("digest_time") or "", (-1, -1))
        today_key = now.strftime("%Y-%m-%d")
        if dh >= 0 and st.data.get("digest") != today_key and (now.hour, now.minute) >= (dh, dm):
            end = now.replace(hour=23, minute=59, second=59)
            todays = [t for t in tasks if parse_iso(t["due"]) and parse_iso(t["due"]) <= end]
            st.data["digest"] = today_key
            if todays:
                overdue = sum(1 for t in todays if parse_iso(t["due"]) < now.replace(hour=0, minute=0))
                lines = ["• " + t["title"] for t in todays[:6]]
                if len(todays) > 6:
                    lines.append("… and %d more" % (len(todays) - 6))
                title = "%d todo%s today" % (len(todays), "" if len(todays) == 1 else "s")
                if overdue:
                    title += " (%d overdue)" % overdue
                subprocess.Popen(["notify-send", "-a", "Vikunja", "-i", ICON, title, "\n".join(lines)],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                digest = len(todays)

        cutoff = now.timestamp() - 14 * 86400
        st.data["sent"] = {k: v for k, v in sent.items() if v > cutoff}
    out({"ok": True, "fired": fired, "digest": digest})


def cmd_notify_one(server, raw):
    """Detached child: show one notification and act on the chosen action."""
    n = json.loads(raw)
    cmd = ["notify-send", "-a", "Vikunja", "-i", ICON, "-u", n["urgency"],
           "-A", "default=Open", "-A", "done=Done", "-A", "snooze=Snooze 1h", "-A", "open=Open",
           n["summary"], n["body"]]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=6 * 3600)
    except (OSError, subprocess.TimeoutExpired):
        return
    action = r.stdout.strip()
    if action == "done":
        try:
            api = Api(server)
            task, _ = api.call("GET", "/tasks/%d" % n["task_id"])
            task["done"] = True
            api.call("POST", "/tasks/%d" % n["task_id"], task)
        except ApiError as e:
            subprocess.run(["notify-send", "-a", "Vikunja", "Could not complete task", str(e)])
        subprocess.run(["omarchy-shell", "-q", "stikkx.vikunja", "refresh"], capture_output=True)
    elif action == "snooze":
        with State(server) as st:
            st.data["snooze"][n["key"]] = now_local().timestamp() + 3600
    elif action in ("open", "default"):
        subprocess.run(["xdg-open", "%s/tasks/%d" % (server, n["task_id"])], capture_output=True)


# -------------------------------------------------------------------- main ---

def main(argv):
    if len(argv) < 3:
        fail("usage: vikunja.py <command> <server>")
    cmd, server = argv[1], norm_server(argv[2])
    if cmd == "login":
        return cmd_login(server)
    if cmd == "logout":
        clear_token(server)
        out({"ok": True})
        return 0
    if cmd == "set-token":
        cmd_set_token(server)
        return 0
    if cmd == "status":
        cmd_status(server)
        return 0
    if cmd == "_notify-one":
        cmd_notify_one(server, argv[3])
        return 0
    if cmd == "parse":  # debugging aid: vikunja.py parse <server> "text"
        res = parse_quick_add(argv[3], [], (17, 0))
        res["due"] = res["due"].isoformat() if res["due"] else None
        out({"ok": True, "parsed": res})
        return 0
    handlers = {"sync": lambda a, p: cmd_sync(a), "add": cmd_add, "update": cmd_update,
                "delete": cmd_delete, "notify": cmd_notify}
    if cmd not in handlers:
        fail("unknown command " + cmd)
    payload = read_payload() if cmd != "sync" else {}
    try:
        handlers[cmd](Api(server), payload)
    except ApiError as e:
        out({"ok": False, "error": str(e), "auth": e.status in (401, 403) or str(e) == "not signed in"})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv) or 0)
