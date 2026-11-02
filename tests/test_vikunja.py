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


if __name__ == "__main__":
    unittest.main()
