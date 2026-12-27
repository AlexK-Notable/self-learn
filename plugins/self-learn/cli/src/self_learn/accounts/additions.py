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
only similar does not count. {without}"""

# OpenAI's models read the same rules more widely than Claude does (trials of 27 December 2026).
_TEXT = {
    ("occasions.read", "openai"): _RESTRAINT.format(
        less="Report less rather than more. ", say="report a moment",
        without="If you cannot point to that row, report nothing for that lesson in that piece."),
    ("occasions.judge", "openai"): _RESTRAINT.format(
        less="Say yes less rather than more. ", say='answer "yes"',
        without='If you cannot point to that row, the answer for that pair is "no", with one exception: when the piece '
                'is cut at the very spot that would show whether the situation arose, it is "cannot-tell". When the row '
                'is there and only what the agent did about it is cut off, it is "yes" with the result "unclear".'),
}


def told(step: str, account: str, instructions: str) -> str:
    """*instructions* as this account gets them. Kept text that already ends with the addition stays as it is."""
    more = _TEXT.get((step, account))
    return instructions if more is None or instructions.endswith(more) else f"{instructions}\n\n{more}"


def parts(step: str, account: str, instructions: str) -> tuple[str, str]:
    """What :func:`told` makes of *instructions*, as the step's own text and the addition ("" for none)."""
    more = _TEXT.get((step, account), "")
    if more and instructions.endswith(more):
        instructions = instructions.removesuffix(more).removesuffix("\n\n")
    return instructions, more
