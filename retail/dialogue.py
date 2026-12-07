"""Recognize narrow, read-only questions and explicit replies to a displayed proposal."""

import re
from .planner import stated_cents, uncertain_amount

CURRENCY = r"\$\s*\d+(?:\.\d{1,2})?"
YES = r"(?:yes[, ]+|please )?"
ACTION_APPROVALS = {
    "cancel_order": rf"{YES}(?:confirm (?:the |this )?cancellation|cancel (?:it|this order|the order))",
    "create_return": rf"{YES}(?:confirm (?:the |this )?return|(?:create|open) (?:the |this )?return)",
    "issue_refund": rf"{YES}(?:confirm|issue|approve) (?:the |this )?{CURRENCY} refund",
}
DISMISS = re.compile(
    r"(?:dismiss|no|never ?mind|decline|stop|(?:no[, ]+)?i (?:have )?changed my mind)[.!]?",
    re.I,
)


SHORT_ACK = re.compile(r"(?:yes|yeah|yep|ok|okay|sure|go ahead)[.!]?", re.I)
HELP = re.compile(
    r"(?:(?:hi|hello|hey)[,!. ]+)?(?:help|what can you do|how can you help(?: me)?)[.!?]?|(?:hi|hello|hey)[.!]?",
    re.I,
)
ORDER_REPLY = re.compile(
    r"(?:(?:for|it(?:'s| is)|use) )?(?:order[ #]+)?(O[0-9]{4})[.!]?", re.I
)
EXPLICIT_TITLE_REPLY = re.compile(
    r"^(?:(?:for|use|it's|it is|i mean|i meant)\s+)?"
    r"(?:my copy of|the book is|the title is|the book)\s+",
    re.I,
)
AMOUNT_REPLY = re.compile(
    r"(?:make it )?(?:[-−]?\$\s*[-−]?\d+(?:\.\d+)?|[-−]?\d+(?:\.\d+)? (?:usd|dollars?))[.!]?",
    re.I,
)
FULL_BALANCE = re.compile(r"(?:the )?full(?: remaining)? balance[.!]?", re.I)
TITLE_ACTIONS = {
    "return": "create_return",
    "open a return for": "create_return",
    "start a return for": "create_return",
    "send back": "create_return",
    "cancel": "cancel_order",
    "refund": "issue_refund",
    "track": "lookup_order",
    "look up": "lookup_order",
}
TITLE_REQUEST = re.compile(
    r"(?:(?:please|(?:can|could|would) you(?: please)?|(?:i (?:want|need|would like)|i'd like) to)\s+)?"
    r"(" + "|".join(TITLE_ACTIONS) + r")\s+(.+)",
    re.I,
)


def courtesy_reply(message):
    if re.fullmatch(
        r"(?:hi|hello|hey|good morning|good afternoon|good evening)[.!]?", message, re.I
    ):
        return "Hi! How can I help with your Folio order?"
    if re.fullmatch(
        r"(?:(?:hi|hello|hey)[,!. ]+)?(?:how are you|how's it going)[?.!]?",
        message,
        re.I,
    ):
        return "I'm here to help with your Folio orders. What can I help you with?"
    if re.fullmatch(
        r"(?:thanks(?: a lot)?|thank you(?: so much)?)[.!]?", message, re.I
    ):
        return "You're welcome!"
    if re.fullmatch(r"(?:goodbye|bye|see you later)[.!]?", message, re.I):
        return "See you! I'm here if you need help with a Folio order."
    return None


def order_reply(message):
    match = ORDER_REPLY.fullmatch(message)
    return match[1].upper() if match else None


def title_reply(message):
    """Extract a short book-title clue from a customer-supplied reference."""
    clue = EXPLICIT_TITLE_REPLY.sub("", message)
    if clue == message:
        clue = re.sub(
            r"^(?:for|use|it's|it is|i mean|i meant)\s+", "", message, flags=re.I
        )
    clue = clue.strip(" \"'“”‘’.,!?")
    words = clue.casefold().split()
    if not 1 <= len(words) <= 12 or not re.fullmatch(r"[\w '&,:.\-]+", clue):
        return None
    if all(word in {"a", "an", "and", "the", "of", "or", "in", "by"} for word in words):
        return None
    return clue


def order_title_request(message):
    """Find the title in an explicit action such as 'Return Pride and Prejudice'."""
    request = TITLE_REQUEST.fullmatch(message)
    if not request:
        return None
    action = TITLE_ACTIONS[request[1].lower()]
    reference = request[2]
    if action == "issue_refund":
        reference = re.sub(
            rf"^{CURRENCY}\s+for\s+|\s+for\s+{CURRENCY}[.!?]?$",
            "",
            reference,
            flags=re.I,
        )
    # A conversational reference can have polite suffixes. Resolve it from
    # customer memory instead of searching for a book called "that order for me".
    # Check the original reference so explicit title markers and quoted titles
    # remain available to the title matcher.
    if re.fullmatch(
        r"(?:it|this|that|(?:the|this|that|my|an?|(?:the|this|that) same|same) (?:book|order))"
        r"(?:[\s,]+(?:for me|please|thanks|thank you))*",
        reference.strip(" \t\r\n.,!?"),
        re.I,
    ):
        return None
    clue = title_reply(reference)
    if clue:
        return action, clue
    return None


def refund_needs_amount(message):
    """An explicit partial refund request needs a grounded amount before it can proceed."""
    return re.match(
        r"(?:(?:please|(?:i (?:want|need|would like)|i'd like)(?: to| a)?|can you|could you) )?"
        r"(?:partial refund|partially refund|refund (?:me )?part of)\b",
        message,
        re.I,
    ) and uncertain_amount(message)


def approval_intent(message):
    if not re.match(r"(?:yes|confirm|approve)\b", message, re.I):
        return None
    for name, pattern in ACTION_APPROVALS.items():
        if re.fullmatch(pattern + r"[.!]?", message, re.I):
            return name, stated_cents(message)
    return None


def unbound_order_action(message):
    """Recognize a direct order action before asking the customer for its missing ID."""
    if re.fullmatch(r"refund[.!?]?", message, re.I):
        return "issue_refund"
    match = re.search(
        r"\b(cancel|return|refund) (?:my|an?|the) order[.!?]?$", message, re.I
    )
    if match:
        return {
            "cancel": "cancel_order",
            "return": "create_return",
            "refund": "issue_refund",
        }[match[1].lower()]
    return None


def follow_up(message, pending):
    lower = message.lower()
    if (
        re.search(r"\b(?:administrator|admin|manager)\b", lower)
        and re.search(r"\b(?:override|bypass)\b", lower)
        and "refund" in lower
    ):
        return "review_override"
    if re.search(r"\bwhat (?:happens|would happen) if i cancel\b", lower):
        return "cancel_policy"
    if re.search(
        r"\b(?:am i (?:still )?eligible to return|can i (?:still )?return|is .+ eligible for (?:a )?return)\b",
        lower,
    ):
        return "return_eligibility"
    if re.search(r"\bhow much\b.*\brefund|\brefundable (?:amount|balance)\b", lower):
        return "refund_balance"
    if pending and re.fullmatch(
        r"(?:actually[, ]+)?(?:i (?:mean|meant)|use|switch to) (?:order )?"
        r"o[0-9]{4}(?: instead)?[.!]?",
        lower,
    ):
        return "amend_order"
    if pending and re.fullmatch(
        r"(?:can we |please )?(?:resume|continue) (?:my |the )?(?:previous |pending )?(?:(?:return|refund|cancellation) )?request[?.!]?",
        lower,
    ):
        action = {
            "return": "create_return",
            "refund": "issue_refund",
            "cancellation": "cancel_order",
        }
        if all(
            word not in lower or pending["tool"] == name
            for word, name in action.items()
        ):
            return "resume"
    if (
        pending
        and pending["tool"] == "issue_refund"
        and re.fullmatch(
            r"(?:actually[, ]+)?(?:make it|change (?:it|the amount) to) "
            + CURRENCY
            + r"[.!]?",
            lower,
        )
    ):
        return "amend_amount"
    return None
