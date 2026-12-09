"""
Ibby's local website.

Run it from inside the ibby folder with:
    source venv/bin/activate
    python app.py
then open http://127.0.0.1:5050 in your browser.

It only listens on 127.0.0.1 ("this computer"), so nobody else can reach it.
All the real work is done by your existing modules; this file just turns
their functions into web pages.
"""

import random
import secrets
import threading
import time
from datetime import date

from flask import Flask, abort, redirect, render_template, request, url_for
from markdown_it import MarkdownIt
from markupsafe import Markup, escape

from guardrail import is_ib_related
from command_terms import COMMAND_TERMS, SPELLING_VARIANTS, find_command_terms, explain_term
from feedback import REMINDER, SKIP_WORDS, check_command_terms, get_feedback
from quiz import generate_question, parse_question, generate_hint, record_result, get_mastery_level
from planner import (load_plans, save_plans, generate_milestones_raw, parse_milestones,
                     display_date, parse_index)
from dates import parse_natural_date, format_natural_date

HOST = "127.0.0.1"  # this computer only — never change this to 0.0.0.0
PORT = 5050  # 5000 is used by macOS AirPlay Receiver

# The only addresses Ibby's pages are served from.
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
ALLOWED_ORIGINS = {f"http://{h}" for h in ALLOWED_HOSTS}

# The menu. Pages that aren't built yet are shown greyed out.
MENU = [
    ("quiz", "Quiz"),
    ("planner", "Planner"),
    ("explain", "Explain"),
    ("feedback", "Feedback"),
]
BUILT_PAGES = {"quiz", "planner", "explain", "feedback"}

CLAUDE_ERROR = "Sorry, I couldn't reach Claude right now. Please try again in a moment."

app = Flask(__name__)


# ---------- Showing Claude's text with headings and bold ----------

# Markdown is the "## heading" / "**bold**" style Claude writes in.
# Raw HTML is switched off, and links and images are switched off too, so a
# reply can never add clickable links or load pictures from the internet.
_markdown = MarkdownIt("commonmark", {"html": False, "breaks": True}).disable(
    ["link", "image", "autolink"])


@app.template_filter("claude_markdown")
def claude_markdown(text):
    """
    Turns Claude's text into safe HTML for a page.
    Step 1: escape ALL HTML, so <script> etc. become harmless plain text.
    Step 2: only then turn Markdown (headings, bold, lists) into HTML.
    """
    safe_text = str(escape(text or ""))
    return Markup(_markdown.render(safe_text))


@app.context_processor
def menu_info():
    """Makes the menu available to every page."""
    return {"menu": MENU, "built_pages": BUILT_PAGES}


@app.before_request
def only_accept_ibby_requests():
    """
    Safety checks that run before every request:
    - The address must be 127.0.0.1 or localhost, so other websites can't
      trick the browser into talking to Ibby under a different name.
    - Every button press (POST) must come from one of Ibby's own pages, so
      another website you visit can't secretly press Ibby's buttons.
    """
    if request.host not in ALLOWED_HOSTS:
        abort(400)

    if request.method == "POST":
        origin = request.headers.get("Origin")
        if origin:
            if origin not in ALLOWED_ORIGINS:
                abort(403)
        else:
            referer = request.headers.get("Referer", "")
            if not any(referer.startswith(o + "/") for o in ALLOWED_ORIGINS):
                abort(403)


def log_claude_error(where):
    """Prints the full error in the terminal only — never on the page."""
    app.logger.exception("Claude call failed in %s", where)


@app.route("/")
def home():
    return render_template("home.html")


# ---------- Explain (command terms) ----------

@app.route("/explain", methods=["GET", "POST"])
def explain():
    """
    Two forms on one page:
    - "paste": find the command terms in a pasted question and explain each one.
    - "lookup": explain one command term (American spellings like "analyze" work).
    """
    context = {
        "terms": sorted(COMMAND_TERMS),
        "pasted_text": "",
        "lookup_text": "",
        "message": None,          # a friendly note (e.g. empty input, not IB)
        "results": [],            # list of (TERM, explanation)
        "active_form": None,      # which form the results belong to
    }

    if request.method == "GET":
        return render_template("explain.html", **context)

    action = request.form.get("action")

    if action == "paste":
        text = request.form.get("text", "").strip()
        context["pasted_text"] = text
        context["active_form"] = "paste"

        if not text:
            context["message"] = "You didn't enter anything — please paste a question or task."
            return render_template("explain.html", **context)

        try:
            related = is_ib_related(text)
        except Exception:
            log_claude_error("explain/paste guardrail")
            context["message"] = CLAUDE_ERROR
            return render_template("explain.html", **context)

        if related is None:
            context["message"] = "I couldn't quite tell if that's IB-related — could you rephrase it?"
            return render_template("explain.html", **context)
        if related is False:
            context["message"] = "That doesn't look like IB coursework — this tool is for breaking down IB-style questions and tasks."
            return render_template("explain.html", **context)

        found = find_command_terms(text)
        if not found:
            context["message"] = "I didn't spot any command terms in that text."
            return render_template("explain.html", **context)

        try:
            context["results"] = [(term.upper(), explain_term(term)) for term in found]
        except Exception:
            log_claude_error("explain/paste explain_term")
            context["message"] = CLAUDE_ERROR
            context["results"] = []
        return render_template("explain.html", **context)

    if action == "lookup":
        term = request.form.get("term", "").strip()
        context["lookup_text"] = term
        context["active_form"] = "lookup"

        if not term:
            context["message"] = "You didn't enter a term — please type one, e.g. 'explain' or 'evaluate'."
            return render_template("explain.html", **context)

        key = SPELLING_VARIANTS.get(term.lower(), term.lower())
        if key not in COMMAND_TERMS:
            context["message"] = f"I don't have '{term}' in my list. Available terms: {', '.join(context['terms'])}"
            return render_template("explain.html", **context)

        try:
            explanation = explain_term(term)
        except Exception:
            log_claude_error("explain/lookup explain_term")
            context["message"] = CLAUDE_ERROR
            return render_template("explain.html", **context)

        context["results"] = [(term.upper(), explanation)]
        return render_template("explain.html", **context)

    abort(400)


# ---------- Quiz ----------
#
# Steps, like the terminal version (run_quiz in quiz.py):
#   start form -> question (up to 3 tries, hint after a wrong answer,
#   50/50 offer on the 3rd try) -> explanation + progress.
#
# The question (including the correct letter) is kept ONLY here on the
# server, in memory. The page just carries a random quiz id. The quiz is
# deleted as soon as it ends, and anything left unfinished is cleared after
# QUIZ_MAX_AGE seconds or when the server stops.

LETTERS = ("A", "B", "C", "D")
MAX_ATTEMPTS = 3
MATH_SUBJECTS = ("mathematics", "math")
MATH_TYPES = ("Standard", "Extended")
QUIZ_MAX_AGE = 2 * 60 * 60  # 2 hours

QUIZ_NOT_IB = "I'm here to help with your IB studies. Try asking me something related to your coursework!"
QUIZ_INCOMPLETE = "Sorry, that question came out incomplete. Please try again for a new one."
QUIZ_GONE = "That quiz has already finished or expired. Start a new question below."

_quizzes = {}
_quizzes_lock = threading.Lock()


def _forget_old_quizzes():
    """Removes quizzes that were left unfinished for too long."""
    cutoff = time.time() - QUIZ_MAX_AGE
    for quiz_id in [q for q, state in _quizzes.items() if state["created"] < cutoff]:
        del _quizzes[quiz_id]


def store_quiz(state):
    with _quizzes_lock:
        _forget_old_quizzes()
        quiz_id = secrets.token_urlsafe(16)
        state["created"] = time.time()
        _quizzes[quiz_id] = state
    return quiz_id


def get_quiz(quiz_id):
    with _quizzes_lock:
        return _quizzes.get(quiz_id or "")


def end_quiz(quiz_id):
    with _quizzes_lock:
        _quizzes.pop(quiz_id, None)


def question_is_complete(q):
    """True if Claude's reply had every line the quiz needs."""
    needed = ("question", "A", "B", "C", "D", "correct", "explanation")
    return all(q.get(key) for key in needed) and q["correct"] in LETTERS


def is_math(subject):
    return subject.strip().lower() in MATH_SUBJECTS


def quiz_page(step, **extra):
    return render_template("quiz.html", step=step, math_subjects=MATH_SUBJECTS,
                           math_types=MATH_TYPES, **extra)


def question_page(quiz_id, state, **extra):
    """Shows the question. Only the question and option texts are sent — never the answer."""
    q = state["q"]
    options = [(letter, q[letter]) for letter in LETTERS if letter not in state["removed"]]
    return quiz_page(
        "question",
        quiz_id=quiz_id,
        subject=state["subject"],
        topic=state["topic"],
        math_type=state["math_type"],
        question=q["question"],
        options=options,
        attempt=state["attempt"],
        max_attempts=MAX_ATTEMPTS,
        offer_lifeline=(state["attempt"] == MAX_ATTEMPTS and not state["lifeline_used"]),
        **extra,
    )


def finish_quiz(quiz_id, state, is_correct):
    """Ends the quiz: records the result, then shows the explanation and progress."""
    q = state["q"]
    end_quiz(quiz_id)  # the answer is no longer kept anywhere on the server

    progress = None
    try:
        stats, streak = record_result(state["subject"], state["topic"], is_correct, state["math_type"])
        progress = {
            "correct": stats["correct"],
            "attempted": stats["attempted"],
            "streak": streak,
            "mastery": get_mastery_level(stats["correct"], stats["attempted"]),
        }
    except Exception:
        app.logger.exception("Could not save quiz progress")

    return quiz_page(
        "done",
        is_correct=is_correct,
        correct_letter=q["correct"],
        correct_text=q[q["correct"]],
        explanation=q["explanation"],
        subject=state["subject"],
        topic=state["topic"],
        math_type=state["math_type"],
        progress=progress,
    )


@app.route("/quiz", methods=["GET", "POST"])
def quiz():
    if request.method == "GET":
        return quiz_page("start", subject="", topic="", math_type="")

    action = request.form.get("action")

    # ----- Make a new question -----
    if action == "start":
        subject = request.form.get("subject", "").strip()
        topic = request.form.get("topic", "").strip()
        math_type = request.form.get("math_type", "").strip().capitalize()
        form = {"subject": subject, "topic": topic, "math_type": math_type}

        if not subject or not topic:
            return quiz_page("start", message="Please type both a subject and a topic.", **form)

        if is_math(subject):
            if math_type not in MATH_TYPES:
                return quiz_page("start", message="Please choose Standard or Extended for Mathematics.", **form)
        else:
            math_type = None
            form["math_type"] = ""

        try:
            # generate_question runs the IB guardrail (is_ib_related) first.
            raw = generate_question(subject, topic, math_type)
        except Exception:
            log_claude_error("quiz generate_question")
            return quiz_page("start", error=CLAUDE_ERROR, **form)

        if raw is None:
            return quiz_page("start", error=QUIZ_NOT_IB, **form)

        q = parse_question(raw)
        if not question_is_complete(q):
            return quiz_page("start", error=QUIZ_INCOMPLETE, **form)

        state = {
            "subject": subject,
            "topic": topic,
            "math_type": math_type,
            "q": q,
            "attempt": 1,
            "removed": set(),
            "lifeline_used": False,
        }
        quiz_id = store_quiz(state)
        return question_page(quiz_id, state)

    # Everything below needs a quiz that is still running.
    quiz_id = request.form.get("quiz_id", "")
    state = get_quiz(quiz_id)
    if state is None:
        return quiz_page("start", subject="", topic="", math_type="", error=QUIZ_GONE)

    # ----- 50/50 on the 3rd try: remove two wrong options -----
    if action == "lifeline":
        if state["attempt"] == MAX_ATTEMPTS and not state["lifeline_used"]:
            wrong_letters = [l for l in LETTERS if l != state["q"]["correct"]]
            state["removed"] = set(random.sample(wrong_letters, 2))
            state["lifeline_used"] = True
        return question_page(quiz_id, state, lifeline_note=True)

    # ----- An answer button -----
    if action == "answer":
        answer = request.form.get("answer", "").strip().upper()
        if answer not in LETTERS or answer in state["removed"]:
            return question_page(quiz_id, state)

        if answer == state["q"]["correct"]:
            return finish_quiz(quiz_id, state, True)

        if state["attempt"] >= MAX_ATTEMPTS:
            return finish_quiz(quiz_id, state, False)

        try:
            hint = generate_hint(state["q"], answer)
        except Exception:
            log_claude_error("quiz generate_hint")
            hint = None

        state["attempt"] += 1
        return question_page(quiz_id, state, wrong_answer=answer, hint=hint)

    abort(400)


# ---------- Planner ----------
#
# Same steps as the terminal planner (planner.py):
#   create: date check -> IB check -> "Is that right?" -> Claude makes the plan -> saved
#   view:   every plan as a checklist (tick a step = mark_milestone)
#   delete: "Are you sure?" first (= delete_plan)
# Plans are saved in plans.json by planner.py's own load_plans / save_plans.

DATE_HELP = ("I couldn't understand that date. Try something like 'May 5th 2026', 'May 5, 2026', "
             "'5 May 2026', or 2026-05-05 (numeric-only dates like 5/5/2026 are ambiguous — "
             "please spell out the month).")
PLANNER_NOT_IB = ("ibby only plans IB-related goals — things like finishing a Math IA, "
                  "or revising for a Biology exam.")
PLANNER_UNCLEAR = "I couldn't quite tell if that's IB-related — could you rephrase it?"
PLAN_UNREADABLE = "Hmm, I couldn't read that as a valid milestone plan."
PLANS_CHANGED = "Your plans changed since this page was opened. Please try again."


def plans_for_page():
    """Turns the saved plans into what the page shows (like view_plans)."""
    today = date.today()
    shown = []
    for plan in load_plans():
        milestones = []
        for m in plan.get("milestones", []):
            due = parse_natural_date(m.get("due_date", ""))
            milestones.append({
                "title": m.get("title", "Untitled"),
                "description": m.get("description", ""),
                "hours": m.get("estimated_hours", "?"),
                "due": display_date(m.get("due_date", "")),
                "completed": bool(m.get("completed")),
                "overdue": (not m.get("completed")) and due is not None and due < today,
                "extension_reason": m.get("extension_reason", ""),
            })
        shown.append({
            "goal": plan.get("goal", ""),
            "deadline": display_date(plan.get("deadline", "")),
            "milestones": milestones,
            "done": sum(1 for m in milestones if m["completed"]),
        })
    return shown


def planner_page(**extra):
    defaults = {"step": "list", "goal": "", "deadline_text": ""}
    defaults.update(extra)
    return render_template("planner.html", plans=plans_for_page(), **defaults)


def find_plan(plans, index_text, goal):
    """
    Finds a plan by its number on the page, and makes sure it is still the
    same plan (same goal) — in case plans.json changed in the meantime.
    """
    idx = parse_index(index_text, len(plans))
    if idx is None or plans[idx].get("goal") != goal:
        return None
    return idx


@app.route("/planner", methods=["GET", "POST"])
def planner():
    if request.method == "GET":
        return planner_page()

    action = request.form.get("action")
    goal = request.form.get("goal", "").strip()

    # ----- Create, step 1: check the date, then the goal -----
    if action == "create":
        deadline_text = request.form.get("deadline", "").strip()
        form = {"goal": goal, "deadline_text": deadline_text}

        if not goal or not deadline_text:
            return planner_page(message="Please type both a goal and a deadline.", **form)

        deadline = parse_natural_date(deadline_text)
        if deadline is None:
            return planner_page(error=DATE_HELP, **form)
        if deadline <= date.today():
            return planner_page(error="That deadline needs to be in the future. Please try again.", **form)

        try:
            related = is_ib_related(goal)
        except Exception:
            log_claude_error("planner guardrail")
            return planner_page(error=CLAUDE_ERROR, **form)
        if related is None:
            return planner_page(error=PLANNER_UNCLEAR, **form)
        if related is False:
            return planner_page(error=PLANNER_NOT_IB, **form)

        return planner_page(step="confirm", goal=goal, deadline_iso=deadline.isoformat(),
                            deadline_nice=format_natural_date(deadline))

    # ----- Create, step 2: "Is that right?" -> No -----
    if action == "change_date":
        return planner_page(goal=goal, deadline_text=request.form.get("deadline_iso", ""))

    # ----- Create, step 3: make the plan with Claude and save it -----
    if action == "generate":
        deadline = parse_natural_date(request.form.get("deadline_iso", ""))
        if not goal or deadline is None or deadline <= date.today():
            return planner_page(error="Something was missing — please fill in the form again.", goal=goal)
        deadline_str = deadline.isoformat()
        retry = {"step": "retry", "goal": goal, "deadline_iso": deadline_str,
                 "deadline_nice": format_natural_date(deadline)}

        try:
            raw = generate_milestones_raw(goal, deadline_str)
        except Exception:
            log_claude_error("planner generate_milestones_raw")
            return planner_page(error=CLAUDE_ERROR, **retry)

        milestones = parse_milestones(raw)
        if milestones is None or not all(isinstance(m, dict) for m in milestones):
            return planner_page(error=PLAN_UNREADABLE, **retry)

        # Saved exactly like create_plan() in planner.py.
        for m in milestones:
            m["completed"] = False
        plans = load_plans()
        plans.append({
            "goal": goal,
            "deadline": deadline_str,
            "milestones": milestones,
        })
        save_plans(plans)
        return planner_page(
            success=(f"Plan saved! '{goal}' now has {len(milestones)} weekly milestones, "
                     f"due by {format_natural_date(deadline)}."),
            new_plan_number=len(plans))

    # ----- Tick or untick a step (like mark_milestone) -----
    if action == "toggle":
        plans = load_plans()
        pidx = find_plan(plans, request.form.get("plan", ""), goal)
        if pidx is None:
            return planner_page(error=PLANS_CHANGED)
        milestones = plans[pidx]["milestones"]
        midx = parse_index(request.form.get("milestone", ""), len(milestones))
        if midx is None:
            return planner_page(error=PLANS_CHANGED)
        milestones[midx]["completed"] = not milestones[midx].get("completed", False)
        save_plans(plans)
        return redirect(url_for("planner") + f"#plan-{pidx + 1}", code=303)

    # ----- Delete, step 1: "Are you sure?" -----
    if action == "delete":
        plans = load_plans()
        pidx = find_plan(plans, request.form.get("plan", ""), goal)
        if pidx is None:
            return planner_page(error=PLANS_CHANGED)
        return planner_page(step="confirm_delete", goal=goal, plan_number=pidx + 1)

    # ----- Delete, step 2: yes -----
    if action == "delete_yes":
        plans = load_plans()
        pidx = find_plan(plans, request.form.get("plan", ""), goal)
        if pidx is None:
            return planner_page(error=PLANS_CHANGED)
        removed = plans.pop(pidx)
        save_plans(plans)
        return planner_page(success=f"Deleted '{removed['goal']}'.")

    # ----- Delete, step 2: no -----
    if action == "delete_no":
        return planner_page(success="Cancelled — nothing was deleted.")

    abort(400)


# ---------- Feedback on a draft ----------
#
# The steps, like the terminal version:
#   write  -> (command-term check) -> review -> send -> result
# The draft is never saved: it travels between steps inside the page itself
# (hidden form fields), and is gone as soon as the page is closed.

def feedback_page(step, draft="", task="", reminder_shown=False, **extra):
    """Shows one step of the Feedback page."""
    return render_template(
        "feedback.html",
        step=step,
        draft=draft,
        task=task,
        reminder_shown=reminder_shown,
        reminder=REMINDER,
        **extra,
    )


def clean_task(task):
    """Empty, "skip" or "none" all mean no task — like the terminal version."""
    task = (task or "").strip()
    return "" if task.lower() in SKIP_WORDS else task


def task_problem_lines(task, unknown):
    """The friendly messages shown when the command term can't be confirmed."""
    if unknown:
        return [f"'{word}' isn't a command term I know." for word in unknown]

    lines = [
        "I couldn't find a command term in CAPITAL LETTERS in your task.",
        "Did you forget to capitalise the command term?",
    ]
    lowercase_terms = find_command_terms(task)
    if lowercase_terms:
        lines.append(
            f"It looks like it might be '{lowercase_terms[0]}' — write it as {lowercase_terms[0].upper()}.")
    return lines


def check_task_then_review(draft, task, reminder_shown):
    """Runs the command-term check, then shows the review step or the problem step."""
    task = clean_task(task)
    if not task:
        return feedback_page("review", draft, task, reminder_shown)

    terms, unknown = check_command_terms(task)
    if terms:
        return feedback_page("review", draft, task, reminder_shown)

    return feedback_page(
        "term_problem", draft, task, reminder_shown,
        problem_lines=task_problem_lines(task, unknown),
        available=", ".join(t.upper() for t in sorted(COMMAND_TERMS)) + " (ANALYZE also works)",
    )


@app.route("/feedback", methods=["GET", "POST"])
def feedback():
    if request.method == "GET":
        return feedback_page("write")

    action = request.form.get("action")
    draft = request.form.get("draft", "").strip()
    task = request.form.get("task", "").strip()
    reminder_shown = request.form.get("reminder_shown") == "1"

    if action == "cancel":
        return feedback_page("cancelled")

    # Step 1: the first form (draft + task).
    if action == "check":
        if not draft:
            return feedback_page(
                "write", draft, task,
                message="You didn't enter a draft — please paste some writing to get feedback on.")
        return check_task_then_review(draft, task, reminder_shown)

    # "Change the task" (from review) or "Retype the task" (from the check).
    if action == "retask":
        return feedback_page("retask", draft, task, reminder_shown)
    if action == "check_task":
        return check_task_then_review(draft, task, reminder_shown)

    # "Continue without a command term": keep the task text, no definitions.
    if action == "continue_without":
        return feedback_page("review", draft, clean_task(task), reminder_shown)

    # "Re-enter my draft" (from review).
    if action == "redraft":
        return feedback_page("redraft", draft, task, reminder_shown)
    if action == "redraft_done":
        previous = request.form.get("previous_draft", "").strip()
        if draft:
            return feedback_page("review", draft, task, reminder_shown)
        return feedback_page(
            "review", previous, task, reminder_shown,
            message="That draft was empty, so I've kept your previous one.")

    # "Send it for feedback": only now does anything go to Claude.
    if action == "send":
        if not draft:
            return feedback_page(
                "write", message="You didn't enter a draft — please paste some writing to get feedback on.")
        task = clean_task(task)
        terms, _ = check_command_terms(task) if task else ([], [])

        try:
            # The guardrail checks the task; if none was given, it checks the draft.
            related = is_ib_related(task if task else draft)
        except Exception:
            log_claude_error("feedback guardrail")
            return feedback_page("error", draft, task, True, message=CLAUDE_ERROR, can_retry=True)

        if related is None:
            return feedback_page(
                "error", draft, task, True,
                message="I couldn't quite tell if that's IB schoolwork — could you rephrase the task and try again?")
        if related is False:
            return feedback_page(
                "error", draft, task, True,
                message="Sorry, that doesn't look like IB schoolwork — this tool gives feedback on drafts for IB tasks.")

        try:
            result = get_feedback(draft, task, terms)
        except Exception:
            log_claude_error("feedback get_feedback")
            return feedback_page("error", draft, task, True, message=CLAUDE_ERROR, can_retry=True)

        if not result:
            return feedback_page(
                "error", draft, task, True,
                message="Sorry, I didn't get any feedback back — please try again.", can_retry=True)

        return feedback_page("result", draft, task, True, feedback_text=result)

    abort(400)


@app.after_request
def dont_store_feedback_pages(response):
    """Tells the browser not to keep copies of Feedback pages (they contain the draft)."""
    if request.endpoint == "feedback":
        response.headers["Cache-Control"] = "no-store"
    return response


if __name__ == "__main__":
    print(f"\nIbby is running at http://{HOST}:{PORT}  (press Ctrl+C to stop)\n")
    app.run(host=HOST, port=PORT, debug=False)
