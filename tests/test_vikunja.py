"""Unit tests for the quick-add parser in scripts/vikunja.py.

Run from the plugin root:  python3 -m unittest discover -s tests
"""

import datetime as dt
import importlib.util
import os
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location(
    "vikunja", os.path.join(HERE, "..", "scripts", "vikunja.py"))
vikunja = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vikunja)

TZ = dt.timezone(dt.timedelta(hours=1))
# Wednesday 2026-10-21 10:00
NOW = dt.datetime(2026, 10, 21, 10, 0, tzinfo=TZ)
PROJECTS = [{"id": 1, "title": "Inbox"}, {"id": 2, "title": "Home"}, {"id": 3, "title": "Homelab"}]


def at(y, m, d, h=17, mi=0):
    return dt.datetime(y, m, d, h, mi, tzinfo=TZ)


class Base(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(vikunja, "now_local", return_value=NOW)
        p.start()
        self.addCleanup(p.stop)

    def date(self, text):
        return vikunja.parse_date_text(text, (17, 0))

    def quick(self, text):
        return vikunja.parse_quick_add(text, PROJECTS, (17, 0))


class DateTests(Base):
    def test_no_date(self):
        self.assertEqual(self.date("Buy milk"), (None, "Buy milk"))

    def test_day_words(self):
        self.assertEqual(self.date("Buy milk today"), (at(2026, 10, 21), "Buy milk"))
        self.assertEqual(self.date("Buy milk tomorrow"), (at(2026, 10, 22), "Buy milk"))
        self.assertEqual(self.date("Milch morgen"), (at(2026, 10, 22), "Milch"))
        self.assertEqual(self.date("Milch übermorgen"), (at(2026, 10, 23), "Milch"))

    def test_weekday_is_next_occurrence(self):
        self.assertEqual(self.date("Call fri")[0], at(2026, 10, 23))
        # same weekday means next week, not today
        self.assertEqual(self.date("Call wednesday")[0], at(2026, 10, 28))

    def test_ambiguous_german_weekday_needs_prefix(self):
        self.assertEqual(self.date("Wie geht es so")[0], None)
        self.assertEqual(self.date("Anrufen am do")[0], at(2026, 10, 22))

    def test_next_week_is_monday(self):
        self.assertEqual(self.date("Plan next week")[0], at(2026, 10, 26))

    def test_relative(self):
        self.assertEqual(self.date("Tea in 2 hours"), (at(2026, 10, 21, 12, 0), "Tea"))
        self.assertEqual(self.date("Tea in 3 days")[0], at(2026, 10, 24, 10, 0))

    def test_iso_and_german_dates(self):
        self.assertEqual(self.date("Tax 2026-11-03")[0], at(2026, 11, 3))
        self.assertEqual(self.date("Tax 03.11.2026")[0], at(2026, 11, 3))
        self.assertEqual(self.date("Tax 25.10.")[0], at(2026, 10, 25))

    def test_german_date_in_past_rolls_to_next_year(self):
        self.assertEqual(self.date("Party 01.01.")[0], at(2027, 1, 1))

    def test_invalid_date_is_ignored(self):
        self.assertEqual(self.date("Thing 31.02.")[0], None)

    def test_time_after_date(self):
        self.assertEqual(self.date("Meet tomorrow 9:30"), (at(2026, 10, 22, 9, 30), "Meet"))
        self.assertEqual(self.date("Meet tomorrow 9am")[0], at(2026, 10, 22, 9, 0))
        self.assertEqual(self.date("Meet tomorrow @14")[0], at(2026, 10, 22, 14, 0))
        self.assertEqual(self.date("Treffen morgen um 18 Uhr")[0], at(2026, 10, 22, 18, 0))

    def test_bare_number_after_date_is_not_a_time(self):
        self.assertEqual(self.date("Buy tomorrow 3 apples"), (at(2026, 10, 22), "Buy 3 apples"))

    def test_bare_time_today_or_tomorrow(self):
        self.assertEqual(self.date("Call 15:00")[0], at(2026, 10, 21, 15, 0))
        self.assertEqual(self.date("Call 08:00")[0], at(2026, 10, 22, 8, 0))

    def test_default_time(self):
        self.assertEqual(vikunja.parse_date_text("x tomorrow", (9, 15))[0], at(2026, 10, 22, 9, 15))


class RepeatTests(unittest.TestCase):
    def test_repeats(self):
        self.assertEqual(vikunja.parse_repeat("Water plants daily"), (86400, 0, "Water plants"))
        self.assertEqual(vikunja.parse_repeat("Bins weekly"), (604800, 0, "Bins"))
        self.assertEqual(vikunja.parse_repeat("x every 2 days"), (172800, 0, "x"))
        self.assertEqual(vikunja.parse_repeat("x every 3 weeks"), (3 * 604800, 0, "x"))
        self.assertEqual(vikunja.parse_repeat("Rent every month"), (0, 1, "Rent"))
        self.assertEqual(vikunja.parse_repeat("Miete monatlich"), (0, 1, "Miete"))
        self.assertEqual(vikunja.parse_repeat("x yearly")[0], 365 * 86400)
        self.assertEqual(vikunja.parse_repeat("No repeat"), (0, 0, "No repeat"))


class QuickAddTests(Base):
    def test_full_example(self):
        r = self.quick("Pay rent 01.11. 9:00 !4 *finance +Home every month")
        self.assertEqual(r["title"], "Pay rent")
        self.assertEqual(r["priority"], 4)
        self.assertEqual(r["project_id"], 2)
        self.assertEqual(r["labels"], ["finance"])
        self.assertEqual(r["due"], at(2026, 11, 1, 9, 0))
        self.assertEqual((r["repeat_after"], r["repeat_mode"]), (0, 1))

    def test_plain_title(self):
        r = self.quick("Just a thing")
        self.assertEqual((r["title"], r["priority"], r["project_id"], r["labels"], r["due"]),
                         ("Just a thing", 0, None, [], None))

    def test_project_exact_beats_prefix(self):
        self.assertEqual(self.quick("x +home")["project_id"], 2)
        self.assertEqual(self.quick("x +homel")["project_id"], 3)

    def test_unknown_project_stays_in_title(self):
        r = self.quick("x +Nope")
        self.assertEqual((r["project_id"], r["title"]), (None, "x +Nope"))

    def test_multiple_and_quoted_labels(self):
        self.assertEqual(self.quick('x *a *"two words" *b')["labels"], ["a", "two words", "b"])

    def test_priority_out_of_range_is_text(self):
        r = self.quick("x !9")
        self.assertEqual((r["priority"], r["title"]), (0, "x !9"))


class ServerTests(unittest.TestCase):
    def test_norm_server(self):
        self.assertEqual(vikunja.norm_server("vikunja.example.org/"), "https://vikunja.example.org")
        self.assertEqual(vikunja.norm_server("http://h:3456"), "http://h:3456")


class ServerKey(unittest.TestCase):
    def test_host_only_keeps_legacy_name(self):
        self.assertEqual(vikunja.server_key("https://vikunja.lab.stikkx.de"), "vikunja.lab.stikkx.de")

    def test_port(self):
        self.assertEqual(vikunja.server_key("http://localhost:3456"), "localhost_3456")

    def test_same_host_different_paths_differ(self):
        a = vikunja.server_key("https://example.org/vikunja-a")
        b = vikunja.server_key("https://example.org/vikunja-b")
        self.assertNotEqual(a, b)
        self.assertEqual(a, "example.org_vikunja-a")

    def test_files_use_key(self):
        self.assertTrue(vikunja.state_file("https://example.org/a").endswith("notified-example.org_a.json"))
        self.assertTrue(vikunja._token_file("https://example.org/a").endswith("token-example.org_a"))


class FakeHttp:
    """Records calls and replays canned responses keyed by (method, path)."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __call__(self, method, url, body=None, headers=None, timeout=None):
        self.calls.append((method, url, body, headers or {}))
        path = url.split("?", 1)[0]
        for (m, suffix), reply in self.responses.items():
            if m == method and path.endswith(suffix):
                return reply, 1
        raise vikunja.ApiError("no fake for %s %s" % (method, url), 500)

    def last(self, method_suffix):
        for method, url, body, headers in reversed(self.calls):
            if url.endswith(method_suffix):
                return method, url, body, headers
        return None


class MacroBackendTests(Base):
    SERVER = "https://macro.lab.example"

    def backend(self, responses=None, token="mak_test"):
        b = vikunja.MacroBackend(self.SERVER, token)
        self.fake = FakeHttp(responses or {})
        p = mock.patch.object(vikunja, "_http", self.fake)
        p.start()
        self.addCleanup(p.stop)
        return b

    def soup_item(self, **props):
        d = {"id": "doc-1", "name": "Fix sign-in", "projectId": "init-9",
             "subType": {"type": "task", "is_completed": False},
             "properties": [{"definition": {"id": pid}, "value": val} for pid, val in props.items()]}
        return {"tag": "document", "data": d}, {"tag": "channel", "data": {}}

    def test_kind_and_app_and_urls(self):
        b = self.backend()
        self.assertEqual(b.kind, "macro")
        self.assertEqual(b.app_name, "Macro")
        self.assertEqual(b.web_url("doc-1"), self.SERVER + "/app/task/doc-1")
        self.assertEqual(b.token_page(), self.SERVER + "/app/settings/api-keys")

    def test_auth_header_variants(self):
        self.backend(responses={("POST", "/items/soup"): {"items": []}}).verify()
        self.assertIn("x-macro-user-api-key", self.fake.last("/items/soup")[3])
        self.backend(responses={("POST", "/items/soup"): {"items": []}}, token="bearer-tok").verify()
        self.assertEqual(self.fake.last("/items/soup")[3].get("Authorization"), "Bearer bearer-tok")

    def test_open_tasks_maps_soup(self):
        good, other = self.soup_item(**{
            vikunja.MACRO_PROP_DUE: {"type": "Date", "value": "2026-10-22T15:00:00Z", "has_time": True},
            vikunja.MACRO_PROP_PRIORITY: {"type": "SelectOption", "value": [vikunja.MACRO_PRIORITY_OPTION[5]]},
        })
        b = self.backend({("POST", "/items/soup"): {"items": [good, other]}})
        tasks = b.open_tasks()
        self.assertEqual(len(tasks), 1)
        t = tasks[0]
        self.assertEqual(t["id"], "doc-1")
        self.assertEqual(t["title"], "Fix sign-in")
        self.assertEqual(t["priority"], 5)
        self.assertEqual(t["project_id"], "init-9")
        self.assertFalse(t["done"])
        self.assertEqual(vikunja.parse_iso(t["due"]), at(2026, 10, 22, 16))

    def test_project_id_prefers_initiative_property(self):
        good, _ = self.soup_item(**{vikunja.MACRO_PROP_PROJECT: {
            "type": "EntityReference",
            "value": [{"entity_id": "init-from-prop", "entity_type": "INITIATIVE"}]}})
        b = self.backend({("POST", "/items/soup"): {"items": [good]}})
        self.assertEqual(b.open_tasks()[0]["project_id"], "init-from-prop")

    def test_done_task_is_excluded_from_open_tasks(self):
        good, _ = self.soup_item(**{vikunja.MACRO_PROP_STATUS: {
            "type": "SelectOption", "value": [vikunja.MACRO_STATUS_COMPLETED]}})
        b = self.backend({("POST", "/items/soup"): {"items": [good]}})
        self.assertEqual(b.open_tasks(), [])          # completed -> not listed
        self.assertTrue(b.get_task("doc-1")["done"])  # still parsed as done

    def test_create_task_builds_properties(self):
        good, _ = self.soup_item()
        b = self.backend({("POST", "/documents/create_task"): {"documentId": "doc-1"},
                          ("POST", "/items/soup"): {"items": [good]}})
        parsed = {"title": "Fix sign-in", "priority": 4, "due": at(2026, 10, 22, 9),
                  "project_id": "init-9", "labels": [], "repeat_after": 0, "repeat_mode": 0,
                  "_default_due": "none"}
        b.create_task(parsed, "init-9", "17:00")
        body = self.fake.last("/documents/create_task")[2]
        self.assertEqual(body["taskName"], "Fix sign-in")
        by_prop = {v["propertyId"]: v["value"] for v in body["propertyValues"]}
        self.assertEqual(by_prop[vikunja.MACRO_PROP_PRIORITY]["option_id"], vikunja.MACRO_PRIORITY_OPTION[4])
        self.assertEqual(by_prop[vikunja.MACRO_PROP_STATUS]["option_id"], vikunja.MACRO_STATUS_NOT_STARTED)
        self.assertTrue(by_prop[vikunja.MACRO_PROP_DUE]["has_time"])
        self.assertEqual(by_prop[vikunja.MACRO_PROP_PROJECT]["reference"]["entity_id"], "init-9")
        self.assertEqual(by_prop[vikunja.MACRO_PROP_PROJECT]["reference"]["entity_type"], "INITIATIVE")

    def test_update_done_sets_completed(self):
        good, _ = self.soup_item(**{vikunja.MACRO_PROP_STATUS: {
            "type": "SelectOption", "value": [vikunja.MACRO_STATUS_COMPLETED]}})
        b = self.backend({("POST", "/items/soup"): {"items": [good]},
                          ("PUT", "/properties/entities/DOCUMENT/doc-1/" + vikunja.MACRO_PROP_STATUS): {}})
        task = b.update_task({"id": "doc-1", "done": True})
        sent = self.fake.last("/properties/entities/DOCUMENT/doc-1/" + vikunja.MACRO_PROP_STATUS)[2]
        self.assertEqual(sent["value"]["option_id"], vikunja.MACRO_STATUS_COMPLETED)
        self.assertTrue(task["done"])

    def test_update_due_and_title(self):
        good, _ = self.soup_item()
        b = self.backend({("POST", "/items/soup"): {"items": [good]},
                          ("PATCH", "/documents/doc-1"): {},
                          ("PUT", "/properties/entities/DOCUMENT/doc-1/" + vikunja.MACRO_PROP_DUE): {}})
        b.update_task({"id": "doc-1", "title": "New", "due_text": "tomorrow 09:00", "default_time": "17:00"})
        self.assertEqual(self.fake.last("/documents/doc-1")[2], {"documentName": "New"})
        sent = self.fake.last("/properties/entities/DOCUMENT/doc-1/" + vikunja.MACRO_PROP_DUE)[2]
        self.assertTrue(sent["value"]["has_time"])

    def test_clear_due_sends_null(self):
        good, _ = self.soup_item()
        b = self.backend({("POST", "/items/soup"): {"items": [good]},
                          ("PUT", "/properties/entities/DOCUMENT/doc-1/" + vikunja.MACRO_PROP_DUE): {}})
        b.update_task({"id": "doc-1", "due_text": "", "default_time": "17:00"})
        self.assertIsNone(self.fake.last("/properties/entities/DOCUMENT/doc-1/" + vikunja.MACRO_PROP_DUE)[2]["value"])

    def test_projects_from_initiatives(self):
        b = self.backend({("GET", "/initiatives"): {"initiatives": [{"id": "i1", "name": "Website"}]}})
        self.assertEqual(b.projects(), [{"id": "i1", "title": "Website", "parent_project_id": 0,
                                         "hex_color": "", "is_archived": False, "is_favorite": False,
                                         "position": 0}])

    def test_user_id_from_auth_service(self):
        b = self.backend({("GET", "/auth/user/me"): {"user_id": "macro|me@example.org"}})
        self.assertEqual(b.user_id(), "macro|me@example.org")
        self.assertEqual(b.user_id(), "macro|me@example.org")  # cached, one call
        self.assertEqual(sum(1 for c in self.fake.calls if c[1].endswith("/auth/user/me")), 1)

    def test_user_id_empty_when_unavailable(self):
        b = self.backend()  # no /auth/user/me fake -> ApiError -> ""
        self.assertEqual(b.user_id(), "")

    def test_create_task_assigns_me(self):
        good, _ = self.soup_item()
        b = self.backend({("POST", "/documents/create_task"): {"documentId": "doc-1"},
                          ("POST", "/items/soup"): {"items": [good]},
                          ("GET", "/auth/user/me"): {"user_id": "macro|me@example.org"}})
        parsed = {"title": "Fix sign-in", "priority": 0, "due": None, "project_id": "",
                  "labels": [], "repeat_after": 0, "repeat_mode": 0, "_default_due": "none"}
        b.create_task(parsed, "", "17:00")
        body = self.fake.last("/documents/create_task")[2]
        by_prop = {v["propertyId"]: v["value"] for v in body["propertyValues"]}
        ref = by_prop[vikunja.MACRO_PROP_ASSIGNEE]
        self.assertEqual(ref["type"], "multi_entity_reference")
        self.assertEqual(ref["references"], [{"entity_id": "macro|me@example.org", "entity_type": "USER"}])

    def test_open_tasks_keeps_only_my_assignee(self):
        mine, _ = self.soup_item(**{vikunja.MACRO_PROP_ASSIGNEE: {
            "type": "EntityReference", "value": [{"entity_id": "macro|me@example.org", "entity_type": "USER"}]}})
        other, _ = self.soup_item(**{vikunja.MACRO_PROP_ASSIGNEE: {
            "type": "EntityReference", "value": [{"entity_id": "macro|you@example.org", "entity_type": "USER"}]}})
        b = self.backend({("POST", "/items/soup"): {"items": [mine, other]},
                          ("GET", "/auth/user/me"): {"user_id": "macro|me@example.org"}})
        tasks = b.open_tasks()
        self.assertEqual([t["id"] for t in tasks], ["doc-1"])
        self.assertEqual(tasks[0]["assignees"], ["macro|me@example.org"])

    def test_open_tasks_follows_cursor(self):
        b = vikunja.MacroBackend(self.SERVER, "mak_test")
        self.fake = FakeHttp({})
        good, _ = self.soup_item()
        second = {"tag": "document", "data": {"id": "doc-2", "name": "Second", "projectId": None,
                  "subType": {"type": "task", "is_completed": False}, "properties": []}}
        pages = [{"items": [good], "next_cursor": "cur1"}, {"items": [second], "next_cursor": None}]
        box = {"n": 0}

        def fake(method, url, body=None, headers=None, timeout=None):
            self.fake.calls.append((method, url, body, headers or {}))
            if url.split("?", 1)[0].endswith("/auth/user/me"):
                return {}, 1
            page = pages[min(box["n"], len(pages) - 1)]
            box["n"] += 1
            return page, 1

        p = mock.patch.object(vikunja, "_http", fake)
        p.start()
        self.addCleanup(p.stop)
        tasks = b.open_tasks()
        self.assertEqual([t["id"] for t in tasks], ["doc-1", "doc-2"])
        self.assertTrue(any("cursor=cur1" in c[1] for c in self.fake.calls))


class KindRoutingTests(unittest.TestCase):
    def test_open_backend_picks_class(self):
        self.assertIsInstance(vikunja.open_backend("https://x", "macro", "t"), vikunja.MacroBackend)
        self.assertIsInstance(vikunja.open_backend("https://x", "vikunja", "t"), vikunja.VikunjaBackend)

    def _detect(self, responses, kind="vikunja", token="t"):
        fake = FakeHttp(responses)
        p = mock.patch.object(vikunja, "_http", fake)
        p.start()
        self.addCleanup(p.stop)
        return vikunja.detect_backend("https://host", kind, token)

    def test_detect_falls_back_to_macro_when_vikunja_missing(self):
        # A Macro host: /api/v1/user is the SPA fallback (empty), /items/soup answers.
        b = self._detect({("GET", "/api/v1/user"): None,
                          ("POST", "/items/soup"): {"items": []}}, kind="vikunja")
        self.assertIsInstance(b, vikunja.MacroBackend)

    def test_detect_keeps_kind_when_token_rejected(self):
        # Correct kind, bad token: verify raises 401 -> no fallback needed.
        b = self._detect({("GET", "/api/v1/user"): None}, kind="vikunja", token="bad")
        # /api/v1/user empty would normally fall back, but with no other API it stays.
        self.assertIsInstance(b, vikunja.VikunjaBackend)


if __name__ == "__main__":
    unittest.main()
