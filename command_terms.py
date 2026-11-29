from dotenv import load_dotenv
from langchain_anthropic import ChatAnthropic
import re

load_dotenv()

model = ChatAnthropic(model="claude-haiku-4-5-20251001")

COMMAND_TERMS = {
    "state": {
        "definition": "Give a short, clear fact or answer without explaining why.",
        "strong_answer": "A strong answer gets straight to the point in one clear sentence, with no extra explanation tacked on.",
    },
    "list": {
        "definition": "Write down a number of things, one after another, without going into detail on any of them.",
        "strong_answer": "A strong answer gives a clean set of separate items and stops there, without turning into mini-explanations.",
    },
    "outline": {
        "definition": "Give the main points of something briefly and in a sensible order, without going deep into any one point.",
        "strong_answer": "A strong answer covers each main point in a logical sequence, briefly, without getting stuck explaining just one part.",
    },
    "describe": {
        "definition": "Paint a detailed picture of what something is like, using specific features or details.",
        "strong_answer": "A strong answer uses specific, concrete details or features, not just a vague general impression.",
    },
    "explain": {
        "definition": "Say how or why something happens, giving reasons so the logic makes sense.",
        "strong_answer": "A strong answer walks through clear cause-and-effect reasoning, not just a restated fact.",
    },
    "discuss": {
        "definition": "Look at a topic from more than one angle, weighing different sides or points of view.",
        "strong_answer": "A strong answer presents multiple viewpoints or factors, weighs them against each other, and reaches a balanced conclusion.",
    },
    "analyse": {
        "definition": "Break something down into its parts to see how they fit together and what they actually mean.",
        "strong_answer": "A strong answer breaks the subject into its components and shows how each part contributes to the whole picture.",
    },
    "evaluate": {
        "definition": "Weigh up the strengths and weaknesses of something and give a judgement on how good, effective, or important it is.",
        "strong_answer": "A strong answer weighs evidence for and against, then gives a clear, justified judgement backed by that evidence.",
    },
    "justify": {
        "definition": "Give solid reasons or evidence that support a decision, opinion, or conclusion.",
        "strong_answer": "A strong answer gives specific, convincing reasons or evidence that directly back up the claim being made.",
    },
    "compare": {
        "definition": "Point out what is similar between two or more things.",
        "strong_answer": "A strong answer names specific similarities, not just a general statement that the things are alike.",
    },
    "contrast": {
        "definition": "Point out what is different between two or more things.",
        "strong_answer": "A strong answer names specific differences, backed by concrete examples from each thing being compared.",
    },
    "identify": {
        "definition": "Pick out and name the key thing (or things) the question is asking for.",
        "strong_answer": "A strong answer names exactly what's being asked for, clearly and without unnecessary explanation.",
    },
    "define": {
        "definition": "Give the precise meaning of a word or term.",
        "strong_answer": "A strong answer gives a precise, accurate meaning using correct terminology, not just a rough description.",
    },
    "suggest": {
        "definition": "Offer a possible idea, explanation, or solution, even without being completely certain it's correct.",
        "strong_answer": "A strong answer offers a reasonable, well-thought-out possibility and briefly says why it makes sense.",
    },
    "predict": {
        "definition": "Say what you think will happen next, based on a pattern or evidence you already have.",
        "strong_answer": "A strong answer makes a clear prediction and ties it directly back to the evidence or pattern that supports it.",
    },
}

# Alternative (e.g. American) spellings mapped to the key used in COMMAND_TERMS.
SPELLING_VARIANTS = {
    "analyze": "analyse",
}


def find_command_terms(text):
    """
    Finds which MYP command terms appear in a question or task, using plain
    Python (case-insensitive, whole words only — no Claude call). Returns the
    terms found, in the order they first appear in the text.
    """
    if not text:
        return []

    matches = []
    for term in COMMAND_TERMS:
        for m in re.finditer(rf"\b{re.escape(term)}\b", text, re.IGNORECASE):
            matches.append((m.start(), term))

    matches.sort(key=lambda pair: pair[0])

    seen = set()
    ordered = []
    for _, term in matches:
        if term not in seen:
            seen.add(term)
            ordered.append(term)
    return ordered


def explain_term(term):
    """
    Uses Claude to explain an MYP command term in simple words, grounded in the
    stored definition, with one short example question in the style of an MYP
    assessment. Returns None if the term isn't one we track.
    """
    key = term.lower()
    info = COMMAND_TERMS.get(SPELLING_VARIANTS.get(key, key))
    if info is None:
        return None

    prompt = f"""Explain the MYP (IB Middle Years Programme) command term "{term}" to a student in simple, friendly words.

Here's a simple definition to build from: {info['definition']}
Here's what a strong answer looks like: {info['strong_answer']}

Give:
1. A simple explanation of what this command term is asking the student to do.
2. One short example question in the style of an MYP assessment that uses this command term.

Keep it brief and easy to understand."""

    return model.invoke(prompt).content
