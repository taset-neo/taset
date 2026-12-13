import tempfile
import unittest
from datetime import date

from taset_neo import simulate
from taset_neo.patterns import title_shape
from taset_neo.store import Store


class ShapeTests(unittest.TestCase):
    def test_varying_parts_are_masked(self):
        self.assertEqual(title_shape("Ticket #4821 · Contoso"), title_shape("Ticket #977 · Globex"))
        self.assertEqual(title_shape("Invoice 2941.pdf"), title_shape("Invoice 77.pdf"))
        self.assertNotEqual(title_shape("Inbox"), title_shape("Drafts"))
        self.assertEqual(title_shape("Priya Shah · Direct message"), title_shape("Marcus Lee · Direct message"))


class SimulationTests(unittest.TestCase):
    def store(self):
        s = Store(tempfile.mkdtemp(), "sim")
        self.addCleanup(s.db.close)
        return s

    def test_routines_found_without_false_recommendations(self):
        for persona in ("support", "finance"):
            s = self.store()
            result = simulate.run(s, persona, days=10, end=date(2026, 11, 20))
            self.assertGreater(result["readings"], 30)
            # Recommendations are judged against "today"; simulated days end recently enough.
            score = simulate.evaluate(s, persona)
            self.assertEqual(score["missed_routines"], [], (persona, score))
            self.assertEqual(score["unplanted_recommendations"], [], (persona, score))

    def test_nothing_recommended_before_three_days(self):
        s = self.store()
        simulate.run(s, "support", days=2)
        score = simulate.evaluate(s, "support")
        self.assertEqual(score["recommended"], 0, score)

    def test_simulated_data_stays_private(self):
        s = self.store()
        simulate.run(s, "finance", days=3)
        self.assertTrue(s.search("invoice")["items"])
        self.assertFalse(s.search("invoice", agent=True)["items"])

    def test_refuses_a_real_workspace(self):
        s = self.store()
        s.ingest("Real note", [{"text": "Real customer data", "locator": "line 1"}], "real:1")
        with self.assertRaises(ValueError):
            simulate.run(s, "support", days=3)

    def test_unknown_persona(self):
        with self.assertRaises(ValueError):
            simulate.run(self.store(), "astronaut")


if __name__ == "__main__":
    unittest.main()
