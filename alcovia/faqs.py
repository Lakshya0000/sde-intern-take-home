"""Select current, visible FAQs and match their questions to a caller's query."""

import re


STOP_WORDS = set(
    "a about after all am an and are at be by can could do does for from get how i in is it "
    "latest many me most much my of on or our per s should the their there to up upon we what "
    "when where which who will with would you your alcovia".split()
)
ALIASES = {
    "applications": "application",
    "bookings": "session",
    "completion": "complete",
    "discounts": "discount",
    "duration": "long",
    "last": "long",
    "length": "long",
    "mentoring": "mentor",
    "mentors": "mentor",
    "methods": "method",
    "missed": "miss",
    "misses": "miss",
    "move": "reschedule",
    "paused": "pause",
    "payment": "pay",
    "payments": "pay",
    "paying": "pay",
    "program": "programme",
    "refunds": "refund",
    "rescheduling": "reschedule",
    "sessions": "session",
    "siblings": "sibling",
    "tracked": "track",
    "tracking": "track",
    "workshops": "workshop",
}
BROAD_TERMS = {"coach", "help", "mentor", "offer", "policy", "programme", "session", "student", "students", "support"}


def terms(text):
    text = re.sub(r"\bmoney back\b", "refund", text.casefold())
    words = re.findall(r"[^\W_]+", text)
    return {ALIASES.get(word, word) for word in words if word not in STOP_WORDS}


def current_faqs(records, today):
    latest = {}
    for entry in sorted(records, key=lambda row: row["updated_at"]):
        if entry["updated_at"] <= today:
            question = " ".join(re.findall(r"[^\W_]+", entry["question"].casefold()))
            latest[entry["audience"], question] = entry
    return tuple(latest.values())


def search(records, role, query):
    query_terms = terms(query)
    audiences = {"all", "internal"} if role == "coach" else {"all"}
    scores = []
    for entry in records:
        if entry["audience"] not in audiences:
            continue
        question_terms = terms(entry["question"])
        if query_terms and query_terms == question_terms:
            scores.append((2, 1, 1, entry))
            continue

        question_hits = query_terms & question_terms
        context_hits = query_terms & (terms(entry["answer"]) | terms(entry["category"]))
        hits = question_hits | context_hits
        if not question_hits or not hits - BROAD_TERMS or len(hits) * 3 < len(query_terms) * 2:
            continue
        if question_terms <= BROAD_TERMS and not context_hits - BROAD_TERMS:
            continue
        scores.append((1, len(question_hits) / len(query_terms), len(hits) / len(query_terms), entry))

    scores.sort(key=lambda score: (*score[:3], score[3]["updated_at"]), reverse=True)
    if not scores:
        return []
    return [entry for *score, entry in scores if tuple(score) == scores[0][:3]]
