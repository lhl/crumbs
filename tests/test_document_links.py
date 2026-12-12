"""Synthetic source comparisons. No personal records or model calls."""

from pathlib import Path
import tempfile
from unittest import TestCase

from crumbs import documents, flighty, foursquare, itinerary
from crumbs.document_links import Candidates
from test_checkins import add, fixture
from test_documents import BLANK
from test_flighty import flight, write_csv
from test_itinerary import calendar, event


def fields(**values):
    return documents.Reading.model_validate(BLANK | values).fields()


class ComparisonTests(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def calendar(self, *events):
        path = self.root / "plans.ics"
        path.write_text(calendar(*events))
        itinerary.import_tripit(self.c, path)

    def flighty(self, *flights):
        path = self.root / "flights.csv"
        write_csv(path, *flights)
        flighty.import_flighty(self.c, path)

    def links(self, doc):
        return Candidates(self.c).links(doc)

    def test_boarding_pass_day_at_departure_and_current_flights_only(self):
        self.flighty(flight())
        self.calendar(event("night", "ZZZ 012 JFK to LHR", ":20250602T020000Z", ":20250602T100000Z"),
                      event("cancel", "ZZZ 012 JFK to LHR", ":20250601T090000Z", extra="STATUS:CANCELLED\n"))
        card = fields(kind="boarding_pass", origin="JFK", destination="LHR", date_text="1 Jun 2025", service="ZZZ 012")
        self.assertEqual(self.links(card), [
            {"provider": "flighty", "events": [1], "basis": "flight-route-day"},
            {"provider": "tripit", "events": [1], "basis": "flight-route-day"}])
        source = Candidates(self.c)
        actual, plan = [source.details(link)["records"][0] for link in source.links(card)]
        self.assertEqual(actual, {"name": "ZZZ012 · JFK → LHR", "starts_at": "2025-06-01 17:30"})
        self.assertEqual(plan["starts_at"], "2025-06-02 02:00:00+00:00")
        for change in ({"origin": None}, {"origin": "ORD"}, {"destination": "CDG"}, {"service": None},
                       {"service": "ZZZ12"}, {"date": None}, {"date": "2025-06-02"}, {"kind": "train_ticket"}):
            self.assertEqual(self.links(card | change), [], change)
        self.flighty(flight(Canceled="true"))
        self.assertEqual([r["provider"] for r in self.links(card)], ["tripit"])
        self.calendar(event("night", "ZZZ 012 JFK to LHR", extra="STATUS:CANCELLED\n", sequence=1))
        self.assertEqual(self.links(card), [])

    def test_unknown_origin_zone_uses_only_date_or_floating_departures(self):
        self.calendar(event("timed", "ZZ 123 QZZ to JFK"), event("date", "ZZ 123 QZZ to JFK",
                      ";VALUE=DATE:20250601", ";VALUE=DATE:20250602"),
                      event("local", "ZZ 123 QZZ to JFK", ":20250601T220000", ":20250602T090000"))
        card = fields(kind="boarding_pass", origin="QZZ", destination="JFK", date_text="2025/6/1", service="ZZ123")
        self.assertEqual([row["events"] for row in self.links(card)], [[2], [3]])

    def test_full_name_and_both_endpoints_of_an_active_lodging_pair(self):
        marker = "GEO:35.0;135.0\n"
        self.calendar(event("start", "Check-in: North Wind Inn", ";VALUE=DATE:20250601", ";VALUE=DATE:20250602", marker),
                      event("end", "Check-out: North Wind Inn", ";VALUE=DATE:20250603", ";VALUE=DATE:20250604", marker))
        card = fields(kind="lodging_confirmation", date_text="2025-06-01", checkout_text="2025-06-03",
                      business="NORTH WIND INN")
        self.assertEqual(self.links(card), [{"provider": "tripit", "events": [1, 2], "basis": "property-dates"}])
        for change in ({"business": "North Wind"}, {"date": None}, {"checkout": None}, {"checkout": "2025-06-04"}):
            self.assertEqual(self.links(card | change), [])
        self.calendar(event("end", "Check-out: North Wind Inn", extra="STATUS:CANCELLED\n", sequence=1))
        self.assertEqual(self.links(card), [])

    def test_receipt_needs_distinctive_exact_name_same_local_day_and_supplied_offset(self):
        c = self.c
        add(c, "a", when="2025-11-23 15:04:00")
        add(c, "b", when="2025-11-23 16:05:00", venue="b")
        add(c, "c", when="2025-11-23 16:05:01")
        add(c, "d", when="2025-11-23 14:59:59")
        add(c, "e", when="2025-11-23 15:04:00", name="Synthetic BBQ Main")
        add(c, "f", when="2025-11-23 15:04:00", name="Bar")
        with c:
            foursquare._store(c, [("g", "2025-11-24 00:05:00", None, "g", "Synthetic BBQ", None, None, None)], 1)
        card = fields(kind="receipt", business="Synthetic-BBQ", date_text="2025-11-24", time="00:05", total="41.23")
        before = dict(c.execute("SELECT * FROM revisions"))
        self.assertEqual(self.links(card), [
            {"provider": "foursquare", "events": [1], "basis": "merchant-day-time", "gap_seconds": 60},
            {"provider": "foursquare", "events": [2], "basis": "merchant-day-time", "gap_seconds": 3600}])
        self.assertEqual(dict(c.execute("SELECT * FROM revisions")), before)
        first = Candidates(c).details(self.links(card)[0])
        self.assertEqual(first["records"], [{"name": "Synthetic BBQ", "starts_at": "2025-11-24 00:04:00"}])
        for change in ({"date": None}, {"time": None}, {"business": "Synthetic"}, {"business": "Bar"}):
            self.assertEqual(self.links(card | change), [])
        add(c, "a", when="2025-11-23 15:04:00", name="Other")
        self.assertEqual([r["events"] for r in self.links(card)], [[2]])
