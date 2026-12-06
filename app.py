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

from guardrail import is_ib_related
from command_terms import COMMAND_TERMS, SPELLING_VARIANTS, find_command_terms, explain_term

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
BUILT_PAGES = {"explain"}

CLAUDE_ERROR = "Sorry, I couldn't reach Claude right now. Please try again in a moment."

app = Flask(__name__)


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


if __name__ == "__main__":
    print(f"\nIbby is running at http://{HOST}:{PORT}  (press Ctrl+C to stop)\n")
    app.run(host=HOST, port=PORT, debug=False)
