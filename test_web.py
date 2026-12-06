"""
Automatic tests for Ibby's website.

Run with:
    source venv/bin/activate
    python test_web.py

Claude is replaced by a fake ("stub") in every test, so these tests never
call the real API and cost nothing. Each stub records what it was asked,
so the tests can check exactly when Claude would have been called.
"""

import os
import unittest

import app as web

BASE = "http://127.0.0.1:5050"


class IbbyTestCase(unittest.TestCase):
    def setUp(self):
        web.app.config["TESTING"] = True
        self.client = web.app.test_client()
        self.calls = []  # every (fake) Claude call made during a test

        # Default stubs: everything is IB-related, explanations are fake text.
        self._originals = {
            "is_ib_related": web.is_ib_related,
            "explain_term": web.explain_term,
        }
        self.set_guardrail(True)
        web.explain_term = lambda term: self._record("explain_term", term, f"FAKE EXPLANATION OF {term}")

    def tearDown(self):
        for name, fn in self._originals.items():
            setattr(web, name, fn)

    # ----- helpers -----

    def _record(self, name, arg, result):
        self.calls.append((name, arg))
        return result

    def set_guardrail(self, answer):
        web.is_ib_related = lambda text: self._record("is_ib_related", text, answer)

    def get(self, path):
        return self.client.get(path, base_url=BASE)

    def post(self, path, data, origin=BASE):
        headers = {"Origin": origin} if origin else {}
        return self.client.post(path, data=data, headers=headers, base_url=BASE)

    def text(self, response):
        return response.get_data(as_text=True)

    def claude_calls(self):
        return [name for name, _ in self.calls]


class SafetyTests(IbbyTestCase):
    def test_runs_only_on_this_computer(self):
        self.assertEqual(web.HOST, "127.0.0.1")

    def test_other_host_names_are_refused(self):
        r = self.client.get("/explain", base_url="http://evil.example:5050")
        self.assertEqual(r.status_code, 400)

    def test_button_press_from_another_website_is_refused(self):
        r = self.post("/explain", {"action": "paste", "text": "EXPLAIN x"}, origin="http://evil.example")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.calls, [])

    def test_button_press_with_no_origin_or_referer_is_refused(self):
        r = self.post("/explain", {"action": "paste", "text": "EXPLAIN x"}, origin=None)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.calls, [])

    def test_button_press_with_ibby_referer_is_allowed(self):
        r = self.client.post("/explain", data={"action": "lookup", "term": "explain"},
                             headers={"Referer": BASE + "/explain"}, base_url=BASE)
        self.assertEqual(r.status_code, 200)

    def test_api_key_never_appears_on_a_page(self):
        key = os.environ.get("ANTHROPIC_API_KEY", "")
        self.assertTrue(key, "expected the key to be loaded from .env")
        pages = [
            self.get("/explain"),
            self.post("/explain", {"action": "lookup", "term": "explain"}),
        ]
        for page in pages:
            self.assertNotIn(key, self.text(page))

    def test_claude_text_is_shown_as_plain_text_not_code(self):
        web.explain_term = lambda term: "<script>alert('hi')</script>"
        r = self.post("/explain", {"action": "lookup", "term": "explain"})
        self.assertNotIn("<script>alert", self.text(r))
        self.assertIn("&lt;script&gt;", self.text(r))

    def test_claude_error_shows_friendly_message_without_details(self):
        def broken(term):
            raise RuntimeError("SECRET-INTERNAL-DETAIL")
        web.explain_term = broken
        r = self.post("/explain", {"action": "lookup", "term": "explain"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("couldn&#39;t reach Claude", self.text(r))
        self.assertNotIn("SECRET-INTERNAL-DETAIL", self.text(r))


class LayoutTests(IbbyTestCase):
    def test_home_page_shows(self):
        r = self.get("/")
        self.assertEqual(r.status_code, 200)
        page = self.text(r)
        self.assertIn("Hi, what do you want to work on?", page)
        for label in ("Quiz", "Planner", "Explain", "Feedback"):
            self.assertIn(f"<h2>{label}</h2>", page)
        # Built pages are clickable cards; the others say "Coming soon".
        self.assertIn('<a class="home-card" href="/explain">', page)
        self.assertEqual(page.count("Coming soon</span>"), 3)

    def test_menu_shows_all_four_pages(self):
        page = self.text(self.get("/explain"))
        for label in ("Quiz", "Planner", "Explain", "Feedback"):
            self.assertIn(label, page)
        self.assertIn('aria-current="page">Explain</a>', page)


class ExplainPasteTests(IbbyTestCase):
    def test_empty_text(self):
        r = self.post("/explain", {"action": "paste", "text": "   "})
        self.assertIn("You didn&#39;t enter anything", self.text(r))
        self.assertEqual(self.calls, [])

    def test_not_ib(self):
        self.set_guardrail(False)
        r = self.post("/explain", {"action": "paste", "text": "Best pizza toppings?"})
        self.assertIn("doesn&#39;t look like IB coursework", self.text(r))
        self.assertEqual(self.claude_calls(), ["is_ib_related"])

    def test_guardrail_unsure(self):
        self.set_guardrail(None)
        r = self.post("/explain", {"action": "paste", "text": "hmm"})
        self.assertIn("could you rephrase it", self.text(r))
        self.assertEqual(self.claude_calls(), ["is_ib_related"])

    def test_no_command_terms(self):
        r = self.post("/explain", {"action": "paste", "text": "Write about volcanoes."})
        self.assertIn("didn&#39;t spot any command terms", self.text(r))
        self.assertEqual(self.claude_calls(), ["is_ib_related"])

    def test_terms_explained_in_order(self):
        r = self.post("/explain", {"action": "paste", "text": "EVALUATE and then explain the causes of WW1"})
        page = self.text(r)
        self.assertIn("Found 2 command terms", page)
        self.assertLess(page.index("FAKE EXPLANATION OF evaluate"), page.index("FAKE EXPLANATION OF explain"))
        self.assertEqual(self.calls, [
            ("is_ib_related", "EVALUATE and then explain the causes of WW1"),
            ("explain_term", "evaluate"),
            ("explain_term", "explain"),
        ])

    def test_pasted_text_stays_in_the_box(self):
        r = self.post("/explain", {"action": "paste", "text": "EXPLAIN osmosis"})
        self.assertIn(">EXPLAIN osmosis</textarea>", self.text(r))


class ExplainLookupTests(IbbyTestCase):
    def test_empty_term(self):
        r = self.post("/explain", {"action": "lookup", "term": ""})
        self.assertIn("You didn&#39;t enter a term", self.text(r))
        self.assertEqual(self.calls, [])

    def test_known_term(self):
        r = self.post("/explain", {"action": "lookup", "term": "Evaluate"})
        self.assertIn("FAKE EXPLANATION OF Evaluate", self.text(r))
        self.assertEqual(self.claude_calls(), ["explain_term"])

    def test_american_spelling(self):
        r = self.post("/explain", {"action": "lookup", "term": "analyze"})
        self.assertIn("FAKE EXPLANATION OF analyze", self.text(r))
        self.assertNotIn("I don&#39;t have", self.text(r))

    def test_unknown_term(self):
        r = self.post("/explain", {"action": "lookup", "term": "explaine"})
        page = self.text(r)
        self.assertIn("I don&#39;t have &#39;explaine&#39; in my list", page)
        self.assertIn("analyse, compare", page)
        self.assertEqual(self.calls, [])

    def test_lookup_does_not_need_the_guardrail(self):
        self.post("/explain", {"action": "lookup", "term": "define"})
        self.assertNotIn("is_ib_related", self.claude_calls())


if __name__ == "__main__":
    unittest.main(verbosity=2)
