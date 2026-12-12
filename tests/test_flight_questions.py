"""Local Ask over generated flight records, including duplicates and calendar timezone changes."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from crumbs import agent, ask, flighty, itinerary
from test_checkins import fixture
from test_flighty import flight, write_csv
from test_itinerary import calendar, event


class FlightQuestions(TestCase):
    def setUp(self):
        self.c = fixture()
        self.addCleanup(self.c.close)
        root = Path(self.enterContext(TemporaryDirectory()))
        records = root / "generated.csv"
        write_csv(records, flight(**{"Diverted To": "LGW"}),
                  flight(**{"Flight Flighty ID": "other", "Flight": "2025", "Date": "2025-05-31",
                            "Gate Departure (Scheduled)": "", "Gate Arrival (Scheduled)": ""}),
                  flight(**{"Flight Flighty ID": "cancel", "Flight": "456", "Canceled": "true"}))
        flighty.import_flighty(self.c, records)
        path = root / "schedule.ics"
        path.write_text(calendar(event("same", "ZZZ012 JFK to LHR", start=":20250602T010000Z",
                                       end=":20250602T110000Z"),
                                 event("canceled", "ZZZ456 JFK to LHR", extra="STATUS:CANCELLED\n"),
                                 event("hotel", "Check-in: Synthetic Inn")))
        itinerary.import_tripit(self.c, path)

    def test_records_are_source_specific_and_keep_departure_day(self):
        chat = Mock(side_effect=AssertionError("owner records stay local"))
        result = agent.run_agent(self.c, "When was my last flight from JFK to LHR in June 2025?", chat=chat)
        self.assertFalse(result["agent"]["used"])
        chat.assert_not_called()
        self.assertIn("2 flight records", result["answer"])
        self.assertIn("Boarding unverified", result["answer"])
        self.assertIn("diverted to LGW", result["answer"])
        self.assertEqual({e["provider"] for e in result["evidence"]["flights"]}, {"flighty", "tripit"})
        self.assertEqual({e["date_basis"] for e in result["flights"]}, {"Flighty date", "departure airport date"})
        self.assertEqual({e["departure_day"] for e in result["flights"]}, {"2025-06-01"})
        for value in ("omit-", "Excluded", "Synthetic Inn"):
            self.assertNotIn(value, json.dumps(result))

    def test_filters_never_silently_widen_to_all_flights(self):
        for tail, count in (("", 3), ("from JFK", 3), ("to LHR in 2025", 3), ("JFK-LHR", 3),
                            ("from JFK to LHR on 2025-06-01", 2), ("ZZZ 012", 2), ("#ZZZ012 in 2025-06", 2),
                            ("in May 2025", 1), ("ZZZ 2025", 1), ("to LGW", 0), ("from LHR", 0),
                            ("on 2025-02-29", 0), ("to London", 0), ("ZZZ456", 0), ("in 2024", 0)):
            with self.subTest(tail=tail):
                result = ask.ask(self.c, f"My flights {tail}?")
                self.assertEqual(len(result["flights"]), count)
                self.assertEqual(result["status"], "answered" if count else "unknown")
        earliest = ask.ask(self.c, "When was my first flight?")
        self.assertEqual([r["departure_day"] for r in earliest["flights"]], ["2025-05-31"])
