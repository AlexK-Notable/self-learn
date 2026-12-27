"""What a step tells the models of one account on top of its instructions (02 §3a.22).

The instructions are made before anybody knows which account will answer. The
addition goes after them, so the part that repeats from call to call stays the
same. Only for the accounts asked over HTTPS: a Claude session's instructions
are fixed before it is booked.
"""

_RESTRAINT = """\
{less}Most pieces hold no moment for most lessons, and a wrong report does more harm than a moment missed. \
Before you {say}, find the one row in which the lesson's own situation arises, and hold every part of that \
situation against it: what kind of work it is, for whom it is done and what is about to happen. Work that is \
only similar does not count. If you cannot point to that row, {otherwise}."""

# OpenAI's models read the same rules more widely than Claude does (trials of 27 December 2026).
_TEXT = {
    ("occasions.read", "openai"): _RESTRAINT.format(
        less="Report less rather than more. ", say="report a moment",
        otherwise="report nothing for that lesson in that piece"),
    ("occasions.judge", "openai"): _RESTRAINT.format(
        less="Say yes less rather than more. ", say='answer "yes"', otherwise='the answer for that pair is "no"'),
}


def told(step: str, account: str, instructions: str) -> str:
    """*instructions* as this account gets them. Kept text that already ends with the addition stays as it is."""
    more = _TEXT.get((step, account))
    return instructions if more is None or instructions.endswith(more) else f"{instructions}\n\n{more}"
