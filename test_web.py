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
            "generate_question": web.generate_question,
            "generate_hint": web.generate_hint,
            "record_result": web.record_result,
            "load_plans": web.load_plans,
            "save_plans": web.save_plans,
            "generate_milestones_raw": web.generate_milestones_raw,
        }
        web._quizzes.clear()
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
        # Built pages are clickable cards; the others say "Use the terminal version".
        self.assertIn('<a class="home-card" href="/quiz">', page)
        self.assertIn('<a class="home-card" href="/planner">', page)
        self.assertIn('<a class="home-card" href="/explain">', page)
        self.assertIn('<a class="home-card" href="/feedback">', page)
        self.assertEqual(page.count("Use the terminal version</span>"), 0)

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


def fake_question(correct="C", missing=None):
    """Claude's quiz reply in the format generate_question asks for."""
    lines = {
        "QUESTION": "Which gas do plants take in for photosynthesis?",
        "A": "Oxygen",
        "B": "Nitrogen",
        "C": "Carbon dioxide",
        "D": "Helium",
        "CORRECT": correct,
        "EXPLANATION": "SECRET-EXPLANATION plants absorb CO2.",
    }
    return "\n".join(f"{k}: {v}" for k, v in lines.items() if k != missing)


class QuizTests(IbbyTestCase):
    START = {"subject": "Science", "topic": "Photosynthesis", "math_type": ""}

    def setUp(self):
        super().setUp()
        self.set_question(fake_question())
        web.generate_hint = lambda q, wrong: self._record("generate_hint", wrong, f"FAKE HINT about {wrong}")
        self.saved = []
        def fake_record(subject, topic, correct, math_type=None):
            self.saved.append((subject, topic, correct, math_type))
            return {"correct": 3, "attempted": 4}, 2
        web.record_result = fake_record

    def set_question(self, raw):
        web.generate_question = lambda subject, topic, math_type=None: self._record(
            "generate_question", (subject, topic, math_type), raw)

    def start(self, **fields):
        data = {"action": "start", **self.START, **fields}
        return self.post("/quiz", data)

    def quiz_id(self, page):
        import re
        return re.search(r'name="quiz_id" value="([^"]+)"', page).group(1)

    def answer(self, quiz_id, letter):
        return self.text(self.post("/quiz", {"action": "answer", "quiz_id": quiz_id, "answer": letter}))

    # ----- start form -----

    def test_start_page(self):
        page = self.text(self.get("/quiz"))
        self.assertIn("images/quiz.png", page)
        self.assertIn('aria-current="page">Quiz</a>', page)
        self.assertIn('value="Standard"', page)
        self.assertIn('value="Extended"', page)

    def test_empty_subject_or_topic(self):
        page = self.text(self.start(subject="", topic="Cells"))
        self.assertIn("Please type both a subject and a topic.", page)
        self.assertEqual(self.calls, [])

    def test_mathematics_needs_a_level(self):
        page = self.text(self.start(subject="Mathematics", topic="Algebra", math_type=""))
        self.assertIn("Please choose Standard or Extended", page)
        self.assertEqual(self.calls, [])
        self.start(subject="math", topic="Algebra", math_type="Extended")
        self.assertEqual(self.calls[-1], ("generate_question", ("math", "Algebra", "Extended")))

    def test_other_subjects_ignore_the_level(self):
        self.start(math_type="Extended")
        self.assertEqual(self.calls, [("generate_question", ("Science", "Photosynthesis", None))])

    def test_not_ib(self):
        self.set_question(None)
        page = self.text(self.start(subject="Cooking", topic="Pasta"))
        self.assertIn("I&#39;m here to help with your IB studies", page)
        self.assertIn("images/error.png", page)
        self.assertEqual(web._quizzes, {})

    def test_claude_error_is_friendly(self):
        def broken(subject, topic, math_type=None):
            raise RuntimeError("SECRET-INTERNAL-DETAIL")
        web.generate_question = broken
        page = self.text(self.start())
        self.assertIn("couldn&#39;t reach Claude", page)
        self.assertNotIn("SECRET-INTERNAL-DETAIL", page)
        self.assertIn("images/error.png", page)

    def test_missing_line_is_friendly(self):
        for raw in (fake_question(missing="D"), fake_question(missing="CORRECT"),
                    fake_question(correct="E"), "Sorry, I can't do that."):
            self.set_question(raw)
            page = self.text(self.start())
            self.assertIn("that question came out incomplete", page)
            self.assertIn("images/error.png", page)
        self.assertEqual(web._quizzes, {})

    # ----- the answer stays on the server -----

    def test_correct_answer_never_in_page_before_it_is_chosen(self):
        import re
        pages = []
        for letter in ("A", "B", "C", "D"):
            self.set_question(fake_question(correct=letter))
            r = self.start()
            self.assertNotIn("Set-Cookie", r.headers)
            page = self.text(r)
            self.assertNotIn("SECRET-EXPLANATION", page)
            pages.append(re.sub(r'name="quiz_id" value="[^"]+"', "", page))
        # The page is exactly the same whichever letter is correct,
        # so nothing in it can give the answer away.
        self.assertEqual(len(set(pages)), 1)

    def test_after_wrong_answer_and_5050_the_page_still_hides_the_answer(self):
        page = self.text(self.start())
        qid = self.quiz_id(page)
        page = self.answer(qid, "A")
        self.assertNotIn("SECRET-EXPLANATION", page)
        self.assertNotIn("Carbon dioxide</strong>", page)

    # ----- answering -----

    def test_correct_first_try(self):
        qid = self.quiz_id(self.text(self.start()))
        page = self.answer(qid, "C")
        self.assertIn("Correct!", page)
        self.assertIn("images/celebrate.png", page)
        self.assertIn("SECRET-EXPLANATION", page)
        self.assertIn("3/4 correct", page)
        self.assertIn("Current streak", page)
        self.assertIn("Improving", page)  # 3/4 = 0.75
        self.assertEqual(self.saved, [("Science", "Photosynthesis", True, None)])
        self.assertNotIn("generate_hint", self.claude_calls())

    def test_quiz_is_cleared_when_it_ends(self):
        qid = self.quiz_id(self.text(self.start()))
        self.assertIn(qid, web._quizzes)
        self.answer(qid, "C")
        self.assertEqual(web._quizzes, {})
        page = self.answer(qid, "C")
        self.assertIn("already finished or expired", page)
        self.assertEqual(len(self.saved), 1)

    def test_wrong_answer_gives_hint(self):
        qid = self.quiz_id(self.text(self.start()))
        page = self.answer(qid, "A")
        self.assertIn("Not quite.", page)
        self.assertIn("FAKE HINT about A", page)
        self.assertIn("images/encourage.png", page)
        self.assertIn("Try 2 of 3", page)
        self.assertNotIn("Use 50/50", page)
        self.assertEqual(self.saved, [])

    def test_5050_offered_only_on_third_try(self):
        qid = self.quiz_id(self.text(self.start()))
        self.answer(qid, "A")
        page = self.answer(qid, "B")
        self.assertIn("Try 3 of 3", page)
        self.assertIn("Use 50/50", page)

    def test_5050_removes_two_wrong_options(self):
        qid = self.quiz_id(self.text(self.start()))
        self.answer(qid, "A")
        self.answer(qid, "B")
        page = self.text(self.post("/quiz", {"action": "lifeline", "quiz_id": qid}))
        self.assertIn("50/50 used!", page)
        self.assertNotIn("Use 50/50", page)
        self.assertEqual(page.count('name="answer"'), 2)
        self.assertIn("Carbon dioxide", page)
        removed = web._quizzes[qid]["removed"]
        self.assertEqual(len(removed), 2)
        self.assertNotIn("C", removed)
        # A removed option can't be chosen.
        page = self.answer(qid, sorted(removed)[0])
        self.assertIn("Try 3 of 3", page)
        self.assertEqual(self.saved, [])

    def test_5050_not_allowed_before_third_try(self):
        qid = self.quiz_id(self.text(self.start()))
        self.post("/quiz", {"action": "lifeline", "quiz_id": qid})
        self.assertEqual(web._quizzes[qid]["removed"], set())

    def test_three_wrong_answers_reveal_the_answer(self):
        qid = self.quiz_id(self.text(self.start()))
        self.answer(qid, "A")
        self.answer(qid, "B")
        page = self.answer(qid, "D")
        self.assertIn("The correct answer was <strong>C: Carbon dioxide</strong>", page)
        self.assertIn("SECRET-EXPLANATION", page)
        self.assertIn("images/encourage.png", page)
        self.assertEqual(self.saved, [("Science", "Photosynthesis", False, None)])
        self.assertEqual(self.claude_calls().count("generate_hint"), 2)
        self.assertEqual(web._quizzes, {})

    def test_invalid_letter_is_ignored(self):
        qid = self.quiz_id(self.text(self.start()))
        page = self.answer(qid, "E")
        self.assertIn("Try 1 of 3", page)
        self.assertNotIn("generate_hint", self.claude_calls())

    def test_hint_failure_still_lets_you_try_again(self):
        def broken(q, wrong):
            raise RuntimeError("SECRET-INTERNAL-DETAIL")
        web.generate_hint = broken
        qid = self.quiz_id(self.text(self.start()))
        page = self.answer(qid, "A")
        self.assertIn("couldn't get a hint right now", page)
        self.assertNotIn("SECRET-INTERNAL-DETAIL", page)
        self.assertIn("Try 2 of 3", page)

    def test_progress_save_failure_is_friendly(self):
        def broken(*args, **kwargs):
            raise OSError("disk full")
        web.record_result = broken
        qid = self.quiz_id(self.text(self.start()))
        page = self.answer(qid, "C")
        self.assertIn("Correct!", page)
        self.assertIn("couldn't save your progress", page)

    def test_old_unfinished_quizzes_are_forgotten(self):
        qid = self.quiz_id(self.text(self.start()))
        web._quizzes[qid]["created"] -= web.QUIZ_MAX_AGE + 1
        self.start()
        self.assertNotIn(qid, web._quizzes)

    def test_math_level_is_kept_for_next_question(self):
        qid = self.quiz_id(self.text(self.start(subject="Mathematics", topic="Algebra", math_type="Standard")))
        page = self.answer(qid, "C")
        self.assertEqual(self.saved, [("Mathematics", "Algebra", True, "Standard")])
        self.assertIn('name="math_type" value="Standard"', page)

    def test_button_from_another_website_is_refused(self):
        r = self.post("/quiz", {"action": "start", **self.START}, origin="http://evil.example")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.calls, [])


def future(days):
    from datetime import date, timedelta
    return (date.today() + timedelta(days=days)).isoformat()


FAKE_MILESTONES = """```json
[
  {"title": "Research", "description": "Read **two** sources <script>x</script>", "estimated_hours": 3, "due_date": "%s"},
  {"title": "Write draft", "description": "Write the first draft", "estimated_hours": 4, "due_date": "%s"}
]
```"""


class PlannerTests(IbbyTestCase):
    GOAL = "Finish my Science lab report"

    def setUp(self):
        super().setUp()
        # A fake plans.json kept in memory — the real file is never touched.
        self.stored = []
        web.load_plans = lambda: __import__("copy").deepcopy(self.stored)
        def fake_save(plans):
            self.stored = __import__("copy").deepcopy(plans)
        web.save_plans = fake_save
        self.set_plan_reply(FAKE_MILESTONES % (future(7), future(14)))

    def set_plan_reply(self, raw):
        web.generate_milestones_raw = lambda goal, deadline: self._record(
            "generate_milestones_raw", (goal, deadline), raw)

    def create(self, goal=None, deadline=None):
        return self.text(self.post("/planner", {
            "action": "create", "goal": self.GOAL if goal is None else goal,
            "deadline": future(30) if deadline is None else deadline}))

    def add_plan(self, goal=None, completed=(False, False), overdue=False):
        self.stored.append({
            "goal": goal or self.GOAL,
            "deadline": future(30),
            "milestones": [
                {"title": "Research", "description": "d1", "estimated_hours": 3,
                 "due_date": "2020-01-01" if overdue else future(7), "completed": completed[0]},
                {"title": "Write draft", "description": "d2", "estimated_hours": 4,
                 "due_date": future(14), "completed": completed[1]},
            ],
        })

    # ----- page -----

    def test_page_shows_owl_and_form(self):
        page = self.text(self.get("/planner"))
        self.assertIn("images/planner.png", page)
        self.assertIn('aria-current="page">Planner</a>', page)
        self.assertIn("You don't have any saved plans yet", page)

    def test_menu_planner_is_clickable(self):
        page = self.text(self.get("/explain"))
        self.assertIn('<a href="/planner"', page)
        self.assertNotIn('class="soon"', page)

    # ----- creating a plan -----

    def test_non_ib_goal_is_refused(self):
        self.set_guardrail(False)
        page = self.create(goal="Plan my birthday party")
        self.assertIn("ibby only plans IB-related goals", page)
        self.assertIn("images/error.png", page)
        self.assertEqual(self.claude_calls(), ["is_ib_related"])
        self.assertEqual(self.stored, [])

    def test_unclear_goal(self):
        self.set_guardrail(None)
        page = self.create()
        self.assertIn("could you rephrase it", page)

    def test_invalid_date(self):
        for bad in ("5/5/2027", "banana", "31 February 2027"):
            page = self.create(deadline=bad)
            self.assertIn("I couldn&#39;t understand that date", page)
            self.assertIn("images/error.png", page)
        self.assertEqual(self.calls, [], "a bad date must not cost an API call")

    def test_past_date(self):
        for past in ("2020-01-01", __import__("datetime").date.today().isoformat()):
            page = self.create(deadline=past)
            self.assertIn("That deadline needs to be in the future", page)
        self.assertEqual(self.calls, [])

    def test_empty_fields(self):
        page = self.create(goal="  ")
        self.assertIn("Please type both a goal and a deadline.", page)
        self.assertEqual(self.calls, [])

    def test_natural_date_is_confirmed(self):
        page = self.create(deadline="May 5th 2099")
        self.assertIn("Got it: May 5th, 2099. Is that right?", page)
        self.assertIn('name="deadline_iso" value="2099-05-05"', page)
        self.assertEqual(self.stored, [], "nothing is saved before Yes")

    def test_no_change_date_goes_back_to_form(self):
        page = self.text(self.post("/planner", {"action": "change_date", "goal": self.GOAL, "deadline_iso": "2099-05-05"}))
        self.assertIn('value="2099-05-05"', page)
        self.assertIn('value="%s"' % self.GOAL, page)

    def test_successful_plan(self):
        deadline = future(30)
        page = self.text(self.post("/planner", {"action": "generate", "goal": self.GOAL, "deadline_iso": deadline}))
        self.assertIn("Plan saved!", page)
        self.assertIn("now has 2 weekly milestones", page)
        self.assertEqual(self.calls, [("generate_milestones_raw", (self.GOAL, deadline))])
        # Saved like create_plan(): goal, deadline, milestones all not completed.
        self.assertEqual(len(self.stored), 1)
        plan = self.stored[0]
        self.assertEqual((plan["goal"], plan["deadline"]), (self.GOAL, deadline))
        self.assertEqual([m["completed"] for m in plan["milestones"]], [False, False])
        # Shown as a checklist, with Claude's text through the safe Markdown function.
        self.assertIn("0/2 done", page)
        self.assertIn("<strong>two</strong>", page)
        self.assertNotIn("<script>x", page)
        self.assertIn('aria-pressed="false"', page)

    def test_unreadable_plan_offers_retry_and_saves_nothing(self):
        self.set_plan_reply("Sorry, here is some prose instead of JSON.")
        page = self.text(self.post("/planner", {"action": "generate", "goal": self.GOAL, "deadline_iso": future(30)}))
        self.assertIn("couldn&#39;t read that as a valid milestone plan", page)
        self.assertIn("Try generating the plan again", page)
        self.assertEqual(self.stored, [])

    def test_claude_error_is_friendly(self):
        def broken(goal, deadline):
            raise RuntimeError("SECRET-INTERNAL-DETAIL")
        web.generate_milestones_raw = broken
        page = self.text(self.post("/planner", {"action": "generate", "goal": self.GOAL, "deadline_iso": future(30)}))
        self.assertIn("couldn&#39;t reach Claude", page)
        self.assertNotIn("SECRET-INTERNAL-DETAIL", page)
        self.assertEqual(self.stored, [])

    def test_generate_rejects_past_date(self):
        page = self.text(self.post("/planner", {"action": "generate", "goal": self.GOAL, "deadline_iso": "2020-01-01"}))
        self.assertIn("please fill in the form again", page)
        self.assertEqual(self.calls, [])

    # ----- ticking steps -----

    def test_ticking_a_step(self):
        self.add_plan()
        r = self.post("/planner", {"action": "toggle", "plan": "1", "goal": self.GOAL, "milestone": "2"})
        self.assertEqual(r.status_code, 303)
        self.assertEqual([m["completed"] for m in self.stored[0]["milestones"]], [False, True])
        page = self.text(self.get("/planner"))
        self.assertIn("1/2 done", page)
        self.assertIn('aria-pressed="true"', page)
        # Ticking again un-ticks it, like mark_milestone.
        self.post("/planner", {"action": "toggle", "plan": "1", "goal": self.GOAL, "milestone": "2"})
        self.assertEqual([m["completed"] for m in self.stored[0]["milestones"]], [False, False])

    def test_tick_refused_if_plans_changed(self):
        self.add_plan(goal="Another goal")
        page = self.text(self.post("/planner", {"action": "toggle", "plan": "1", "goal": self.GOAL, "milestone": "1"}))
        self.assertIn("Your plans changed", page)
        self.assertEqual([m["completed"] for m in self.stored[0]["milestones"]], [False, False])

    def test_tick_bad_numbers(self):
        self.add_plan()
        for plan, step in (("9", "1"), ("1", "9"), ("x", "1")):
            page = self.text(self.post("/planner", {"action": "toggle", "plan": plan, "goal": self.GOAL, "milestone": step}))
            self.assertIn("Your plans changed", page)

    def test_overdue_label(self):
        self.add_plan(overdue=True)
        self.assertIn("OVERDUE", self.text(self.get("/planner")))
        self.stored = []
        self.add_plan(overdue=True, completed=(True, False))
        self.assertNotIn("OVERDUE —", self.text(self.get("/planner")))

    # ----- deleting -----

    def test_delete_asks_first(self):
        self.add_plan()
        page = self.text(self.post("/planner", {"action": "delete", "plan": "1", "goal": self.GOAL}))
        self.assertIn("Are you sure you want to delete", page)
        self.assertIn(self.GOAL, page)
        self.assertEqual(len(self.stored), 1, "nothing is deleted before Yes")

    def test_delete_yes(self):
        self.add_plan(goal="Keep me")
        self.add_plan()
        page = self.text(self.post("/planner", {"action": "delete_yes", "plan": "2", "goal": self.GOAL}))
        self.assertIn("Deleted &#39;%s&#39;." % self.GOAL, page)
        self.assertEqual([p["goal"] for p in self.stored], ["Keep me"])

    def test_delete_no(self):
        self.add_plan()
        page = self.text(self.post("/planner", {"action": "delete_no"}))
        self.assertIn("Cancelled — nothing was deleted.", page)
        self.assertEqual(len(self.stored), 1)

    def test_delete_refused_if_plans_changed(self):
        self.add_plan(goal="Different plan")
        page = self.text(self.post("/planner", {"action": "delete_yes", "plan": "1", "goal": self.GOAL}))
        self.assertIn("Your plans changed", page)
        self.assertEqual(len(self.stored), 1)

    # ----- safety -----

    def test_button_from_another_website_is_refused(self):
        self.add_plan()
        r = self.post("/planner", {"action": "delete_yes", "plan": "1", "goal": self.GOAL}, origin="http://evil.example")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(len(self.stored), 1)

    def test_goal_html_is_shown_as_text(self):
        self.add_plan(goal="<b>bold</b> goal")
        page = self.text(self.get("/planner"))
        self.assertNotIn("<b>bold</b>", page)
        self.assertIn("&lt;b&gt;bold&lt;/b&gt;", page)


if __name__ == "__main__":
    unittest.main(verbosity=2)
