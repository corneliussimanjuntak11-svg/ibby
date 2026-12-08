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

from flask import Flask, abort, redirect, render_template, request, url_for
from markdown_it import MarkdownIt
from markupsafe import Markup, escape

from guardrail import is_ib_related
from command_terms import COMMAND_TERMS, SPELLING_VARIANTS, find_command_terms, explain_term
from feedback import REMINDER, SKIP_WORDS, check_command_terms, get_feedback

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
BUILT_PAGES = {"explain", "feedback"}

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
