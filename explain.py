from guardrail import is_ib_related
from command_terms import COMMAND_TERMS, find_command_terms, explain_term


def handle_paste_question():
    text = input("\nPaste your question or task: ").strip()
    if not text:
        print("You didn't enter anything — please paste a question or task.")
        return

    related = is_ib_related(text)
    if related is None:
        print("I couldn't quite tell if that's IB-related — could you rephrase it?")
        return
    if related is False:
        print("That doesn't look like IB coursework — this tool is for breaking down IB-style questions and tasks.")
        return

    terms = find_command_terms(text)
    if not terms:
        print("\nI didn't spot any command terms in that text.")
        return

    print(f"\nFound {len(terms)} command term(s):")
    for term in terms:
        print(f"\n--- {term.upper()} ---")
        print(explain_term(term))


def handle_lookup_term():
    term = input("\nWhich command term would you like to look up? ").strip()
    if not term:
        print("You didn't enter a term — please type one, e.g. 'explain' or 'evaluate'.")
        return

    if term.lower() not in COMMAND_TERMS:
        available = ", ".join(sorted(COMMAND_TERMS))
        print(
            f"\nI don't have '{term}' in my list. Available terms: {available}")
        return

    print(f"\n--- {term.upper()} ---")
    print(explain_term(term))


def main():
    while True:
        print("\n=== Command Term Explainer ===")
        print("1. Paste a question or task")
        print("2. Look up one term")
        print("3. Exit")

        choice = input("Choose an option (1-3): ").strip()

        if choice == "1":
            handle_paste_question()
        elif choice == "2":
            handle_lookup_term()
        elif choice == "3":
            print("Goodbye!")
            break
        else:
            print("Please choose a number from 1 to 3.")


if __name__ == "__main__":
    main()
