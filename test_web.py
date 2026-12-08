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
            "get_feedback": web.get_feedback,
        }
        self.set_guardrail(True)
        web.explain_term = lambda term: self._record("explain_term", term, f"FAKE EXPLANATION OF {term}")
        self.set_feedback_reply("**Strengths**\n1. \"more jobs\" — clear reason.")

    def tearDown(self):
        for name, fn in self._originals.items():
            setattr(web, name, fn)

    # ----- helpers -----

    def _record(self, name, arg, result):
        self.calls.append((name, arg))
        return result

    def set_feedback_reply(self, reply):
        web.get_feedback = lambda draft, task, terms: self._record(
            "get_feedback", (draft, task, tuple(terms)), reply)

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
        self.assertIn('<a class="home-card" href="/feedback">', page)
        self.assertEqual(page.count("Coming soon</span>"), 2)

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


class MarkdownTests(IbbyTestCase):
    """Claude's text shows headings and bold, but HTML can never run."""

    def render(self, text):
        return str(web.claude_markdown(text))

    def test_headings_bold_and_lists(self):
        html = self.render("## Strengths\n**Good** point\n\n1. one\n2. two")
        self.assertIn("<h2>Strengths</h2>", html)
        self.assertIn("<strong>Good</strong>", html)
        self.assertIn("<ol>", html)

    def test_html_is_escaped_first(self):
        html = self.render("<script>alert('x')</script> <img src=x onerror=alert(1)> <b>hi</b>")
        self.assertNotIn("<script", html)
        self.assertNotIn("<img", html)
        self.assertNotIn("<b>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_links_and_images_are_not_created(self):
        html = self.render("[click](javascript:alert(1)) ![p](http://example.com/x.png) <http://example.com>")
        self.assertNotIn("<a ", html)
        self.assertNotIn("<img", html)

    def test_explain_page_shows_formatting(self):
        web.explain_term = lambda term: "## What it means\n**Break it down**"
        page = self.text(self.post("/explain", {"action": "lookup", "term": "analyse"}))
        self.assertIn("<h2>What it means</h2>", page)
        self.assertIn("<strong>Break it down</strong>", page)


class FeedbackTests(IbbyTestCase):
    DRAFT = "Many people move to cities because there are more jobs."
    TASK = "MYP Individuals and Societies (Geography): EXPLAIN why many people move from villages to cities."

    def step(self, action, **fields):
        data = {"action": action, "draft": "", "task": "", "reminder_shown": "0"}
        data.update(fields)
        return self.text(self.post("/feedback", data))

    def test_write_page_shows_examples_and_owl(self):
        page = self.text(self.get("/feedback"))
        self.assertIn("Paste your draft here, not the task.", page)
        self.assertIn("EXPLAIN why many people move from villages to cities.", page)
        self.assertIn("images/feedback.png", page)
        self.assertIn('aria-current="page">Feedback</a>', page)

    def test_empty_draft(self):
        page = self.step("check", draft="   ", task=self.TASK)
        self.assertIn("You didn&#39;t enter a draft", page)
        self.assertIn("images/error.png", page)
        self.assertEqual(self.calls, [])

    def test_valid_task_goes_to_review_with_reminder(self):
        page = self.step("check", draft=self.DRAFT, task=self.TASK)
        self.assertIn("Check before sending", page)
        self.assertIn("Your draft", page)
        self.assertIn(self.DRAFT, page)
        self.assertIn("Reminder: this feedback is guidance only.", page)
        for label in ("1. Send it for feedback", "2. Re-enter my draft", "3. Change the task", "4. Cancel"):
            self.assertIn(label, page)
        self.assertIn("images/thinking.png", page)
        self.assertEqual(self.calls, [], "nothing may go to Claude before Send")

    def test_reminder_shows_only_first_time_on_review(self):
        page = self.step("redraft_done", draft="new draft", task="", reminder_shown="1")
        self.assertIn("Check before sending", page)
        self.assertNotIn("Reminder: this feedback is guidance only.", page)

    def test_skip_words_mean_no_task(self):
        for word in ("", "skip", "NONE"):
            page = self.step("check", draft=self.DRAFT, task=word)
            self.assertIn("(none — skipped)", page)

    def test_unknown_command_term(self):
        page = self.step("check", draft=self.DRAFT, task="MYP: EXPLAINE why")
        self.assertIn("&#39;EXPLAINE&#39; isn&#39;t a command term I know.", page)
        self.assertNotIn("&#39;MYP&#39;", page)
        self.assertIn("ANALYSE, COMPARE", page)
        for label in ("1. Retype the task", "2. Continue without a command term", "3. Cancel"):
            self.assertIn(label, page)
        self.assertIn("images/error.png", page)
        self.assertEqual(self.calls, [])

    def test_no_capitals_asks_if_forgot(self):
        page = self.step("check", draft=self.DRAFT, task="explain why people move")
        self.assertIn("Did you forget to capitalise the command term?", page)
        self.assertIn("write it as EXPLAIN", page)

    def test_analyze_spelling_accepted(self):
        page = self.step("check", draft=self.DRAFT, task="ANALYZE the graph")
        self.assertIn("Check before sending", page)

    def test_retype_and_continue_without(self):
        self.assertIn('name="action" value="check_task"', self.step("retask", draft=self.DRAFT, task="EXPLAINE"))
        page = self.step("check_task", draft=self.DRAFT, task="EXPLAIN it")
        self.assertIn("Check before sending", page)
        page = self.step("continue_without", draft=self.DRAFT, task="EXPLAINE why")
        self.assertIn("Check before sending", page)
        self.assertIn("EXPLAINE why", page)

    def test_redraft_empty_keeps_previous(self):
        page = self.step("redraft_done", draft="  ", previous_draft="old draft", task="")
        self.assertIn("kept your previous one", page)
        self.assertIn("old draft", page)

    def test_cancel_sends_nothing(self):
        page = self.step("cancel", draft=self.DRAFT, task=self.TASK)
        self.assertIn("Cancelled — nothing was sent.", page)
        self.assertNotIn(self.DRAFT, page)
        self.assertEqual(self.calls, [])

    def test_send_gives_feedback_with_reminder_and_terms(self):
        page = self.step("send", draft=self.DRAFT, task=self.TASK, reminder_shown="1")
        self.assertIn("<strong>Strengths</strong>", page)
        self.assertIn("Reminder: this feedback is guidance only.", page)
        self.assertEqual(self.calls, [
            ("is_ib_related", self.TASK),
            ("get_feedback", (self.DRAFT, self.TASK, ("explain",))),
        ])

    def test_send_without_task_checks_the_draft(self):
        self.step("send", draft=self.DRAFT, task="skip", reminder_shown="1")
        self.assertEqual(self.calls[0], ("is_ib_related", self.DRAFT))
        self.assertEqual(self.calls[1], ("get_feedback", (self.DRAFT, "", ())))

    def test_send_not_ib_is_refused(self):
        self.set_guardrail(False)
        page = self.step("send", draft="pizza recipe", task="rate my pizza", reminder_shown="1")
        self.assertIn("doesn&#39;t look like IB schoolwork", page)
        self.assertIn("images/error.png", page)
        self.assertEqual(self.claude_calls(), ["is_ib_related"])

    def test_send_unclear(self):
        self.set_guardrail(None)
        page = self.step("send", draft=self.DRAFT, task="", reminder_shown="1")
        self.assertIn("could you rephrase the task", page)
        self.assertEqual(self.claude_calls(), ["is_ib_related"])

    def test_claude_error_is_friendly_and_can_retry(self):
        def broken(draft, task, terms):
            raise RuntimeError("SECRET-INTERNAL-DETAIL")
        web.get_feedback = broken
        page = self.step("send", draft=self.DRAFT, task=self.TASK, reminder_shown="1")
        self.assertIn("couldn&#39;t reach Claude", page)
        self.assertNotIn("SECRET-INTERNAL-DETAIL", page)
        self.assertIn("Try again", page)

    def test_empty_reply(self):
        self.set_feedback_reply("")
        page = self.step("send", draft=self.DRAFT, task=self.TASK, reminder_shown="1")
        self.assertIn("didn&#39;t get any feedback back", page)

    def test_draft_html_is_shown_as_text(self):
        page = self.step("check", draft="<script>alert(1)</script>", task="")
        self.assertNotIn("<script>alert(1)", page)

    def test_feedback_pages_are_not_stored_by_the_browser(self):
        r = self.post("/feedback", {"action": "check", "draft": self.DRAFT, "task": ""})
        self.assertEqual(r.headers.get("Cache-Control"), "no-store")

    def test_draft_is_not_saved_anywhere(self):
        before = set(os.listdir("."))
        self.step("send", draft=self.DRAFT, task=self.TASK, reminder_shown="1")
        self.assertEqual(set(os.listdir(".")), before)
        with web.app.test_request_context():
            from flask import session
            self.assertEqual(dict(session), {})

    def test_button_from_another_website_is_refused(self):
        r = self.post("/feedback", {"action": "send", "draft": self.DRAFT, "task": ""}, origin="http://evil.example")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
