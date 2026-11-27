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
    notify <server>     stdin {lead_minutes, digest_time, name?} due/reminder notifications

Every command acts on one server; the panel calls it once per configured
Vikunja instance. Tokens and notification state are keyed per server.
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

def server_key(server):
    """File-safe id for a server: host[_port][_path]. Host-only servers keep
    the original (pre multi-instance) names so existing state carries over."""
    u = urllib.parse.urlparse(server)
    key = u.netloc.replace(":", "_") or "default"
    path = u.path.strip("/")
    if path:
        key += "_" + re.sub(r"[^A-Za-z0-9.-]+", "_", path)
    return key


def _token_file(server):
    return os.path.join(CONF_DIR, "token-" + server_key(server))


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


def _http(method, url, body=None, headers=None, timeout=TIMEOUT):
    """One request. Returns (parsed_json_or_None, total_pages). Never follows
    redirects, so the token only reaches the configured host."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with _opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
            pages = resp.headers.get("x-pagination-total-pages")
    except urllib.error.HTTPError as e:
        msg = "HTTP %d" % e.code
        try:
            payload = json.loads(e.read())
            msg = payload.get("message") or payload.get("error") or msg
        except Exception:
            pass
        if e.code in (401, 403):
            msg = "token rejected (%s) — sign in again" % msg
        raise ApiError(msg, e.code)
    except urllib.error.URLError as e:
        raise ApiError("cannot reach %s (%s)" % (url, e.reason))
    except TimeoutError:
        raise ApiError("request to %s timed out" % url)
    result = json.loads(raw) if raw else None
    return result, int(pages) if pages and pages.isdigit() else 1


class Backend:
    """Per-server API. Subclasses map the shared commands onto one service
    (Vikunja or Macro); every method returns the same slim shapes."""

    kind = "vikunja"
    app_name = "Vikunja"

    def __init__(self, server, token=None):
        self.server = server
        self.token = token if token is not None else load_token(server)
        if not self.token:
            raise ApiError("not signed in", 401)

    # -- override points
    def verify(self):
        raise NotImplementedError

    def projects(self):
        return []

    def open_tasks(self):
        raise NotImplementedError

    def default_project_id(self):
        return 0

    def create_task(self, parsed, project_id, default_time):
        raise NotImplementedError

    def update_task(self, payload):
        raise NotImplementedError

    def delete_task(self, task_id):
        raise NotImplementedError

    def web_url(self, task_id):
        return "%s/tasks/%s" % (self.server, task_id)

    def token_page(self):
        return self.server


def open_backend(server, kind, token=None):
    return MacroBackend(server, token) if kind == "macro" else VikunjaBackend(server, token)


def detect_backend(server, kind, token=None):
    """Backend for `server`, self-correcting a missing or wrong `kind` by
    probing the other API when the configured one is not there."""
    b = open_backend(server, kind, token)
    try:
        b.verify()
        return b
    except ApiError as e:
        if e.status in (401, 403):
            return b
    other = "macro" if kind == "vikunja" else "vikunja"
    ob = open_backend(server, other, token)
    try:
        ob.verify()
        return ob
    except ApiError as e:
        # The other API exists but rejected the token -> that is the real kind.
        return ob if e.status in (401, 403) else b


class VikunjaBackend(Backend):
    kind = "vikunja"

    def __init__(self, server, token=None):
        super().__init__(server, token)
        self.base = server + "/api/v1"

    def call(self, method, path, body=None, query=None):
        url = self.base + path
        if query:
            url += "?" + urllib.parse.urlencode(query, doseq=True)
        res, pages = _http(method, url, body,
                           {"Authorization": "Bearer " + self.token, "Accept": "application/json"})
        return res, pages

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

    # -- commands
    def verify(self):
        user, _ = self.call("GET", "/user")
        if not isinstance(user, dict):
            raise ApiError("no Vikunja API at %s — wrong server URL or kind?" % self.server)
        return {"username": user.get("username", ""), "name": user.get("name", "")}

    def projects(self):
        return fetch_projects(self)

    def open_tasks(self):
        return fetch_open_tasks(self)

    def default_project_id(self):
        return default_project_id(self)

    def token_page(self):
        return self.server + "/user/settings/api-tokens"

    def create_task(self, parsed, project_id, default_time):
        if not project_id:
            fail("no project to add the task to")
        due = parsed["due"]
        if due is None and (parsed.get("_default_due") == "today" or parsed["repeat_after"] or parsed["repeat_mode"]):
            h, mi = parse_hhmm(default_time)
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
        task, _ = self.call("PUT", "/projects/%d/tasks" % int(project_id), body)
        attach_labels(self, task["id"], parsed["labels"])
        if parsed["labels"]:
            task, _ = self.call("GET", "/tasks/%d" % task["id"])
        return slim_task(task)

    def update_task(self, p):
        task_id = int(p.get("id") or 0)
        if not task_id:
            fail("missing task id")
        # Vikunja's update replaces the whole task, so fetch, merge, post back.
        task, _ = self.call("GET", "/tasks/%d" % task_id)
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
        saved, _ = self.call("POST", "/tasks/%d" % task_id, task)
        return slim_task(saved)

    def delete_task(self, task_id):
        self.call("DELETE", "/tasks/%d" % int(task_id))


# Macro system property definitions and options (crates/system_properties).
MACRO_PROP_ASSIGNEE = "00000001-0000-0000-0000-000000000001"
MACRO_PROP_STATUS = "00000001-0000-0000-0000-000000000002"
MACRO_PROP_PRIORITY = "00000001-0000-0000-0000-000000000003"
MACRO_PROP_DUE = "00000001-0000-0000-0000-000000000004"
MACRO_PROP_PROJECT = "00000001-0000-0000-0000-000000000014"
MACRO_STATUS_NOT_STARTED = "00000001-0000-0000-0002-000000000001"
MACRO_STATUS_COMPLETED = "00000001-0000-0000-0002-000000000004"
MACRO_PRIORITY_OPTION = {
    1: "00000001-0000-0000-0003-000000000001",
    2: "00000001-0000-0000-0003-000000000001",
    3: "00000001-0000-0000-0003-000000000002",
    4: "00000001-0000-0000-0003-000000000003",
    5: "00000001-0000-0000-0003-000000000004",
}
MACRO_PRIORITY_VALUE = {
    "00000001-0000-0000-0003-000000000001": 2,
    "00000001-0000-0000-0003-000000000002": 3,
    "00000001-0000-0000-0003-000000000003": 4,
    "00000001-0000-0000-0003-000000000004": 5,
}


class MacroBackend(Backend):
    """Self-hosted Macro workspace: API under <server>/dss, tasks are documents
    with sub-type `task`. Auth is a Settings → API Keys key (mak_…) sent as
    x-macro-user-api-key, or a bearer token."""

    kind = "macro"
    app_name = "Macro"

    def __init__(self, server, token=None):
        super().__init__(server, token)
        self.base = server + "/dss"
        self._me = None

    def _auth_headers(self):
        headers = {"Accept": "application/json"}
        if self.token.startswith("mak_"):
            headers["x-macro-user-api-key"] = self.token
        else:
            headers["Authorization"] = "Bearer " + self.token
        return headers

    def call(self, method, path, body=None, query=None):
        url = self.base + path
        if query:
            url += "?" + urllib.parse.urlencode(query, doseq=True)
        res, _ = _http(method, url, body, self._auth_headers())
        return res

    def user_id(self):
        """The signed-in user's Macro entity id (used to assign tasks to "me"),
        resolved from the auth service (<server>/auth/user/me) and cached.
        Returns "" when it cannot be resolved, so tasks still work unassigned."""
        if self._me is None:
            try:
                data, _ = _http("GET", self.server + "/auth/user/me", None,
                                self._auth_headers())
                self._me = str((data or {}).get("user_id") or "")
            except ApiError:
                self._me = ""
        return self._me

    # -- commands
    def verify(self):
        self.call("POST", "/items/soup", {"limit": 1})
        return {"username": "", "name": ""}

    def token_page(self):
        return self.server + "/app/settings/api-keys"

    def web_url(self, task_id):
        return "%s/app/task/%s" % (self.server, task_id)

    def projects(self):
        try:
            data = self.call("GET", "/initiatives")
        except ApiError:
            return []
        items = data.get("initiatives", data.get("items")) if isinstance(data, dict) else data
        out = []
        for p in items or []:
            if not p.get("id"):
                continue
            out.append({"id": str(p["id"]), "title": p.get("name") or p.get("title") or "",
                        "parent_project_id": 0, "hex_color": "", "is_archived": False,
                        "is_favorite": False, "position": p.get("position") or 0})
        return out

    def open_tasks(self):
        body = {
            "document_filters": {"sub_types": ["task"], "task_filters": {"include_cbm_atm_nc": True}},
            "limit": 500, "sort_method": "property",
            "sort_property_definition_id": MACRO_PROP_DUE, "sort_direction": "asc",
        }
        out, cursor = [], None
        for _ in range(60):  # the soup caps at 500/page; follow next_cursor
            data = self.call("POST", "/items/soup", body,
                             {"cursor": cursor} if cursor else None)
            for it in (data or {}).get("items", []):
                if it.get("tag") != "document":
                    continue
                d = it.get("data") or {}
                if (d.get("subType") or {}).get("type") != "task":
                    continue
                out.append(self._slim(d))
            cursor = (data or {}).get("next_cursor")
            if not cursor:
                break
        # Only my own open todos: drop completed tasks and tasks assigned to
        # other people. Falls back to the full list when the user id cannot be
        # resolved.
        me = self.user_id()
        out = [t for t in out if not t["done"] and (not me or me in t["assignees"])]
        return out

    def _slim(self, d):
        props = {}
        for p in d.get("properties") or []:
            props[(p.get("definition") or {}).get("id")] = p.get("value") or {}
        done = bool((d.get("subType") or {}).get("is_completed"))
        status = props.get(MACRO_PROP_STATUS) or {}
        if status.get("type") == "SelectOption" and MACRO_STATUS_COMPLETED in (status.get("value") or []):
            done = True
        due = ""
        dv = props.get(MACRO_PROP_DUE) or {}
        if dv.get("type") == "Date" and dv.get("value"):
            dd = parse_iso(dv["value"])
            if dd:
                due = dd.isoformat()
        priority = 0
        pv = props.get(MACRO_PROP_PRIORITY) or {}
        if pv.get("type") == "SelectOption":
            for oid in pv.get("value") or []:
                if oid in MACRO_PRIORITY_VALUE:
                    priority = MACRO_PRIORITY_VALUE[oid]
        # The task's "Project" in Macro is the initiative property; the
        # document's projectId is just the folder it is filed in.
        project_id = ""
        ref = props.get(MACRO_PROP_PROJECT) or {}
        if ref.get("type") == "EntityReference":
            for r in ref.get("value") or []:
                if r.get("entity_type") == "INITIATIVE" and r.get("entity_id"):
                    project_id = str(r["entity_id"])
                    break
        if not project_id and d.get("projectId"):
            project_id = str(d["projectId"])
        assignees = []
        av = props.get(MACRO_PROP_ASSIGNEE) or {}
        if av.get("type") == "EntityReference":
            for r in av.get("value") or []:
                if r.get("entity_type") == "USER" and r.get("entity_id"):
                    assignees.append(str(r["entity_id"]))
        return {
            "id": str(d.get("id")), "title": d.get("name") or "", "description": "",
            "done": done, "due": due, "priority": priority,
            "project_id": project_id,
            "assignees": assignees,
            "repeat_after": 0, "repeat_mode": 0, "percent_done": 0,
            "identifier": "", "is_favorite": False, "labels": [], "reminders": [],
        }

    def get_task(self, task_id):
        body = {"document_filters": {"document_ids": [str(task_id)]}, "limit": 1}
        data = self.call("POST", "/items/soup", body)
        for it in (data or {}).get("items", []):
            if it.get("tag") == "document":
                return self._slim(it.get("data") or {})
        return {"id": str(task_id), "title": "", "description": "", "done": False, "due": "",
                "priority": 0, "project_id": "", "assignees": [], "repeat_after": 0,
                "repeat_mode": 0, "percent_done": 0, "identifier": "", "is_favorite": False,
                "labels": [], "reminders": []}

    def create_task(self, parsed, project_id, default_time):
        values = []
        if parsed["priority"] in MACRO_PRIORITY_OPTION:
            values.append({"propertyId": MACRO_PROP_PRIORITY,
                           "value": {"type": "select_option", "option_id": MACRO_PRIORITY_OPTION[parsed["priority"]]}})
        due = parsed["due"]
        if due is None and parsed.get("_default_due") == "today":
            h, mi = parse_hhmm(default_time)
            due = now_local().replace(hour=h, minute=mi, second=0, microsecond=0)
            if due <= now_local():
                due = due.replace(hour=23, minute=59)
        if due:
            values.append({"propertyId": MACRO_PROP_DUE,
                           "value": {"type": "date", "value": to_iso(due), "has_time": True}})
        if project_id:
            values.append({"propertyId": MACRO_PROP_PROJECT,
                           "value": {"type": "entity_reference",
                                     "reference": {"entity_id": str(project_id), "entity_type": "INITIATIVE"}}})
        me = self.user_id()
        if me:
            values.append({"propertyId": MACRO_PROP_ASSIGNEE,
                           "value": {"type": "multi_entity_reference",
                                     "references": [{"entity_id": me, "entity_type": "USER"}]}})
        if values:
            values.insert(0, {"propertyId": MACRO_PROP_STATUS,
                              "value": {"type": "select_option", "option_id": MACRO_STATUS_NOT_STARTED}})
        body = {"taskName": parsed["title"], "markdown": None, "projectId": None,
                "teamId": None, "propertyValues": values or None}
        res = self.call("POST", "/documents/create_task", body) or {}
        doc_id = res.get("documentId") or res.get("document_id")
        if not doc_id:
            fail("Macro did not return a task id")
        return self.get_task(doc_id)

    def _set_property(self, task_id, prop_id, value):
        self.call("PUT", "/properties/entities/DOCUMENT/%s/%s" % (task_id, prop_id), {"value": value})

    def _prio_value(self, priority):
        oid = MACRO_PRIORITY_OPTION.get(int(priority or 0))
        return {"type": "select_option", "option_id": oid} if oid else None

    def _due_value(self, txt, p):
        if txt == "" or txt.lower() in ("none", "no", "-", "clear"):
            return None
        due, rest = parse_date_text(txt, parse_hhmm(p.get("default_time")))
        if due is None:
            fail("could not understand due date '%s'" % txt)
        return {"type": "date", "value": to_iso(due), "has_time": True}

    def _write_markdown(self, task_id, text):
        try:
            cur = self.call("GET", "/documents/%s/markdown" % task_id) or {}
            self.call("PUT", "/documents/%s/markdown" % task_id,
                      {"markdown": text or "", "expectedRevision": cur.get("revision")})
        except ApiError:
            pass

    def update_task(self, p):
        task_id = str(p.get("id") or "")
        if not task_id:
            fail("missing task id")
        if p.get("title"):
            self.call("PATCH", "/documents/%s" % task_id, {"documentName": p["title"]})
        if "description" in p:
            self._write_markdown(task_id, p.get("description"))
        if "due_text" in p:
            self._set_property(task_id, MACRO_PROP_DUE, self._due_value((p.get("due_text") or "").strip(), p))
        elif "due" in p:
            self._set_property(task_id, MACRO_PROP_DUE,
                               {"type": "date", "value": p["due"], "has_time": True} if p["due"] else None)
        if "priority" in p:
            self._set_property(task_id, MACRO_PROP_PRIORITY, self._prio_value(p["priority"]))
        if p.get("project_id"):
            self._set_property(task_id, MACRO_PROP_PROJECT,
                               {"type": "entity_reference",
                                "reference": {"entity_id": str(p["project_id"]), "entity_type": "INITIATIVE"}})
        if "done" in p:
            self._set_property(task_id, MACRO_PROP_STATUS,
                               {"type": "select_option",
                                "option_id": MACRO_STATUS_COMPLETED if p["done"] else MACRO_STATUS_NOT_STARTED})
        return self.get_task(task_id)

    def delete_task(self, task_id):
        self.call("DELETE", "/documents/%s" % task_id)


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

def cmd_login(kind, server):
    name = "Macro" if kind == "macro" else "Vikunja"
    print("%s: %s" % (name, server))
    if kind == "macro":
        print("Create an API key in Macro → Settings → API Keys, then paste it here.")
    else:
        print("Create an API token in Vikunja → Settings → API Tokens with permissions")
        print("for projects (read_all) and tasks + labels (all), then paste it here.")
    print("Opening the token page in your browser…\n")
    page = server + ("/app/settings/api-keys" if kind == "macro" else "/user/settings/api-tokens")
    try:
        subprocess.Popen(["xdg-open", page],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass
    token = getpass.getpass("API token (input hidden): ").strip()
    if not token:
        print("No token entered.")
        return 1
    try:
        who = detect_backend(server, kind, token).verify()
    except ApiError as e:
        print("Token check failed: %s" % e)
        input("\nPress Enter to close…")
        return 1
    where = store_token(server, token)
    print("\nSigned in%s — token stored in %s." % (
        (" as %s" % who.get("username")) if who.get("username") else "",
        "the GNOME keyring" if where == "keyring" else _token_file(server) + " (0600)"))
    subprocess.run(["omarchy-shell", "-q", "stikkx.vikunja", "refresh"], capture_output=True)
    input("\nPress Enter to close…")
    return 0


def cmd_set_token(kind, server):
    """stdin {token}: verify, then store. Used by the panel."""
    token = (read_payload().get("token") or "").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if not token:
        fail("paste a token first")
    try:
        who = detect_backend(server, kind, token).verify()
    except ApiError as e:
        fail("token check failed: %s" % e)
    where = store_token(server, token)
    out({"ok": True, "username": who.get("username", ""), "storedIn": where})


def cmd_status(kind, server):
    token = load_token(server)
    if not token:
        out({"ok": True, "signedIn": False})
        return
    try:
        who = detect_backend(server, kind, token).verify()
        out({"ok": True, "signedIn": True, "username": who.get("username", ""),
             "name": who.get("name", "")})
    except ApiError as e:
        out({"ok": True, "signedIn": e.status not in (401, 403), "error": str(e)})


def cmd_sync(api):
    out({"ok": True, "projects": api.projects(), "tasks": api.open_tasks(),
         "defaultProjectId": api.default_project_id(), "fetchedAt": now_local().isoformat()})


def cmd_add(api, p):
    text = (p.get("text") or "").strip()
    if not text:
        fail("empty task")
    projects = api.projects()
    parsed = parse_quick_add(text, projects, parse_hhmm(p.get("default_time")))
    if not parsed["title"]:
        fail("task title is empty after parsing")
    parsed["_default_due"] = p.get("default_due")
    project_id = parsed["project_id"] or p.get("project_id") or api.default_project_id()
    if not project_id and projects:
        project_id = projects[0]["id"]
    out({"ok": True, "task": api.create_task(parsed, project_id, p.get("default_time"))})


EDITABLE = ("title", "description", "done", "priority", "project_id", "is_favorite", "percent_done")


def cmd_update(api, p):
    out({"ok": True, "task": api.update_task(p)})


def cmd_delete(api, p):
    task_id = p.get("id")
    if not task_id:
        fail("missing task id")
    api.delete_task(task_id)
    out({"ok": True, "id": task_id})


# ---------------------------------------------------------- notifications ---

def state_file(server):
    return os.path.join(STATE_DIR, "notified-" + server_key(server) + ".json")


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


def spawn_notification(api, task, summary, body, urgency, key):
    child = json.dumps({"task_id": task["id"], "summary": summary, "body": body,
                        "urgency": urgency, "key": key, "kind": api.kind, "app": api.app_name})
    subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), "_notify-one", api.server, child],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def cmd_notify(api, p):
    lead = max(0, int(p.get("lead_minutes") or 0))
    # Set by the panel when several Vikunja instances are configured.
    name = (p.get("name") or "").strip()
    now = now_local()
    tasks = api.open_tasks()
    projects = {str(pr["id"]): pr["title"] for pr in api.projects()}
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
                key = "%s:%s" % (t["id"], suffix)
                if key in sent and key not in snooze:
                    continue
                if key in snooze and snooze[key] > now.timestamp():
                    continue
                snooze.pop(key, None)
                sent[key] = now.timestamp()
                proj = projects.get(str(t["project_id"]), "")
                if suffix.startswith("rem:"):
                    summary = "Reminder: " + t["title"]
                    body = "Due " + human_delta(due, now) if due else "Reminder"
                else:
                    summary = ("Overdue: " if due <= now else "Due ") + t["title"]
                    body = human_delta(due, now).capitalize() + " · " + due.strftime("%a %H:%M")
                if proj:
                    body += " · " + proj
                if name:
                    body += " · " + name
                urgency = "critical" if (due and due <= now) or t["priority"] >= 4 else "normal"
                spawn_notification(api, t, summary, body, urgency, key)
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
                if name:
                    title = name + ": " + title
                subprocess.Popen(["notify-send", "-a", api.app_name, "-i", ICON, title, "\n".join(lines)],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                digest = len(todays)

        cutoff = now.timestamp() - 14 * 86400
        st.data["sent"] = {k: v for k, v in sent.items() if v > cutoff}
    out({"ok": True, "fired": fired, "digest": digest})


def cmd_notify_one(server, raw):
    """Detached child: show one notification and act on the chosen action."""
    n = json.loads(raw)
    app = n.get("app") or "Vikunja"
    cmd = ["notify-send", "-a", app, "-i", ICON, "-u", n["urgency"],
           "-A", "default=Open", "-A", "done=Done", "-A", "snooze=Snooze 1h", "-A", "open=Open",
           n["summary"], n["body"]]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=6 * 3600)
    except (OSError, subprocess.TimeoutExpired):
        return
    action = r.stdout.strip()
    if action == "done":
        try:
            detect_backend(server, n.get("kind") or "vikunja").update_task({"id": n["task_id"], "done": True})
        except ApiError as e:
            subprocess.run(["notify-send", "-a", app, "Could not complete task", str(e)])
        subprocess.run(["omarchy-shell", "-q", "stikkx.vikunja", "refresh"], capture_output=True)
    elif action == "snooze":
        with State(server) as st:
            st.data["snooze"][n["key"]] = now_local().timestamp() + 3600
    elif action in ("open", "default"):
        subprocess.run(["xdg-open", open_backend(server, n.get("kind") or "vikunja").web_url(n["task_id"])],
                       capture_output=True)


# -------------------------------------------------------------------- main ---

def main(argv):
    kind = "vikunja"
    args = []
    for a in argv[1:]:
        if a.startswith("--kind="):
            kind = a[7:].strip().lower() or "vikunja"
        else:
            args.append(a)
    if kind not in ("vikunja", "macro"):
        kind = "vikunja"
    if len(args) < 2:
        fail("usage: vikunja.py <command> <server> [args] [--kind=k]")
    cmd, server = args[0], norm_server(args[1])
    rest = args[2:]
    if cmd == "login":
        return cmd_login(kind, server)
    if cmd == "logout":
        clear_token(server)
        out({"ok": True})
        return 0
    if cmd == "set-token":
        cmd_set_token(kind, server)
        return 0
    if cmd == "status":
        cmd_status(kind, server)
        return 0
    if cmd == "_notify-one":
        cmd_notify_one(server, rest[0])
        return 0
    if cmd == "parse":  # debugging aid: vikunja.py parse <server> "text"
        res = parse_quick_add(rest[0] if rest else "", [], (17, 0))
        res["due"] = res["due"].isoformat() if res["due"] else None
        out({"ok": True, "parsed": res})
        return 0
    handlers = {"sync": lambda a, p: cmd_sync(a), "add": cmd_add, "update": cmd_update,
                "delete": cmd_delete, "notify": cmd_notify}
    if cmd not in handlers:
        fail("unknown command " + cmd)
    payload = read_payload() if cmd != "sync" else {}
    try:
        handlers[cmd](detect_backend(server, kind), payload)
    except ApiError as e:
        out({"ok": False, "error": str(e), "auth": e.status in (401, 403) or str(e) == "not signed in"})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv) or 0)
