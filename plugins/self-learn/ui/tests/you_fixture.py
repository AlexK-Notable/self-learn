"""A made-up ``user-model`` read for the "You" page's tests and screenshots.

Everything here is invented: the person, their projects and their words.
"""

from __future__ import annotations

import copy


def _m(n, at, quote=None, *, situation, project="garden-app", mood="plain", picked=None, shows=None):
    return {"id": f"mo-{n:08x}", "at": at, "project": project, "quote": quote, "picked": picked,
            "situation": situation, "shows": shows or "how they weigh speed against care", "mood": mood}


def _b(n, title, because, *, limits=None, moments=(), against=(), yields_to=(), standing="unreviewed",
       strength="Seen in six conversations over the last two months.", used=0, recent=(),
       more=0, about="work", held_since="2026-09-14", lapsed_at=None, dropped_because=None):
    return {"id": f"um-{n:04x}", "r": n, "title": title, "because": because, "limits": limits,
            "yields_to": list(yields_to), "about": about, "strength": strength, "standing": standing,
            "moments": list(moments), "more_moments": more, "against": list(against),
            "used": {"count": used, "recent": [{"case": c, "date": d} for c, d in recent]},
            "held_since": held_since, "lapsed_at": lapsed_at, "dropped_because": dropped_because}


PRINCIPLES = [
    _b(0xa101, "You would rather a change be small and certain than large and clever.",
       "Again and again you asked for the narrower fix, even when the wider one was ready.",
       limits="Except when the narrow fix would only hide the real fault.",
       moments=[_m(1, "2026-11-02T14:05:00Z", "Just the one line. I don't want the refactor riding along with a bug fix.",
                   situation="Reviewing a pull request that also renamed a module"),
                _m(2, "2026-11-19T22:40:00Z", "smaller.", situation="Choosing between two patches", mood="tired"),
                _m(3, "2026-12-01T09:12:00Z", situation="Asked whether to fold the cleanup into the fix",
                   picked="Keep them separate")],
       against=[_m(4, "2026-10-21T16:30:00Z",
                   "Fine, rewrite the parser. Patching it again is how we got here.",
                   situation="A parser that had been patched four times", mood="frustrated")],
       more=4, used=7, recent=[("case-1a2b3c4d", "2026-12-10"), ("case-5e6f7a8b", "2026-12-08")]),
    _b(0xa102, "You check the real thing before you trust a report about it.",
       "You keep asking agents to show the live value rather than the file that should set it.",
       limits="Except for small, reversible changes, where you let a read-through do.",
       moments=[_m(5, "2026-11-11T11:00:00Z",
                   "The config file is what we meant. What the running service actually loaded is what happened. "
                   "Show me the second one before you tell me it worked, every time, even when it's boring.",
                   situation="An agent said a setting had been applied", project="home-server"),
                _m(6, "2026-11-30T08:45:00Z", "Ha, 'should be fine' is my least favourite phrase.",
                   situation="Reading a status update", mood="joking")],
       yields_to=[{"id": "um-a101", "title": "You would rather a change be small and certain than large and clever."}],
       used=3, recent=[("case-9c0d1e2f", "2026-12-12")]),
    _b(0xa103, "You want to be told plainly, without labels you have to decode.",
       "You rewrote several of its reports into ordinary sentences and said why.",
       moments=[_m(7, "2026-10-29T19:20:00Z", "What does 'tier C' mean to someone who didn't build it?",
                   situation="Reading a settings page", mood="unsure")],
       standing="confirmed", used=12, recent=[("case-3a4b5c6d", "2026-12-14")]),
    _b(0xa104, "When nobody is around to ask, you would rather it decide and say so than wait.",
       "You said you never want to find work stalled for your answer when it could have been decided.",
       limits="Except when it would spend money, need an administrator password, or show something to other people.",
       moments=[_m(8, "2026-11-12T23:10:00Z", "If you can see it's going to be a problem, why not just fix it?",
                   situation="Finding a task that had waited three days", mood="frustrated")]),
    _b(0xa105, "You keep your own tools simple, because you are their only user.",
       "You turned down extra review layers on a tool only you use, twice.",
       moments=[_m(9, "2026-11-05T10:00:00Z", "This is for me. A backup and a way back is plenty.",
                   situation="Planning a one-time migration", mood="warm")]),
    _b(0xa106, "You like to see the reasoning, not just the verdict.",
       "You asked for the why behind three recommendations in a row.", standing="yours",
       moments=[_m(10, "2026-12-03T13:30:00Z", "Walk me through it.", situation="A one-line recommendation")]),
]

GROUPS = [
    {"about": "pace", "label": "How you like to work", "items": [
        _b(0xb201, "You do long stretches late at night and come back to them in the morning.",
           "Most of your conversations start after ten in the evening.",
           strength="Seen across most of the last three months.",
           moments=[_m(11, "2026-12-02T01:40:00Z", "Going to sleep. Keep going, I'll read it in the morning.",
                       situation="Handing work over at night", mood="tired")]),
        _b(0xb202, "You read the summary first and open the detail only when something looks off.",
           "You rarely open the long reports, but you open every one that mentions a failure.", strength=None),
        _b(0xb203, "You prefer one clear recommendation to a menu of options.",
           "When it offered four options you asked which one it would pick.",
           moments=[_m(12, "2026-11-25T17:00:00Z", "Which one would you do?", situation="Given four options")]),
    ]},
    {"about": "code", "label": "Code", "items": [
        _b(0xb204, "You keep scripts out of the project unless the project needs them.",
           "You moved three helper scripts into a personal folder.", about="code"),
        _b(0xb205, "You want tests to be able to fail.",
           "You asked twice whether a new test would catch the bug it was written for.", about="code",
           limits="Except for tiny changes, where reading the diff is enough."),
        _b(0xb206, "You name things after what they do, not how they were built.",
           "You renamed two modules away from the name of the library inside them.", about="code"),
    ]},
    {"about": "words", "label": "Writing", "items": [
        _b(0xb207, "You notice when a sentence hands you a chore.", "Twice you objected to status lines that handed you work.",
           moments=[_m(13, "2026-11-12T23:12:00Z", "Never show me that line again.", situation="A status line",
                       mood="frustrated")], about="words"),
        _b(0xb208, "You prefer short headings in plain words.", "You shortened four headings it wrote.",
           about="words"),
    ]},
]

YOURS = [
    _b(0xc301, "I only want a second opinion when the change touches someone else's code.",
       "You told it this on this page.", standing="yours", strength=None, held_since="2026-12-11"),
    _b(0xc302, "Mornings are for reading, not for deciding.", "You told it this in a conversation.",
       standing="yours", strength=None, held_since="2026-11-28"),
]

DROPPED = [
    _b(0xd401, "You want every change reviewed by two agents.", "Inferred from one busy week.",
       lapsed_at="2026-12-09", dropped_because="You said it was not you.", strength=None),
    _b(0xd402, "You prefer dark themes.", "You switched the theme once.", lapsed_at="2026-11-20",
       dropped_because="One switch was not enough to go on.", strength=None),
]

USER_MODEL = {
    "state": "ok",
    "portrait": {"at": "2026-12-14T04:10:00Z", "paragraphs": [
        "You build things carefully and alone, mostly late at night, and you expect the agents working "
        "for you to be as careful when you are asleep as when you are watching.",
        "You trust what you can see running more than what a report says should be running. When "
        "something has gone wrong more than once you stop patching and want the cause found.",
        "You are short with jargon and with sentences that hand you work, and warm when something "
        "simply works. You would rather it decide and tell you than leave a question waiting.",
    ]},
    "reading": {"through": "2026-12-13", "turns": 4120, "moments": 512, "conversations": 214,
                "problem": None},
    "principles": PRINCIPLES,
    "groups": GROUPS,
    "yours": YOURS,
    "dropped": DROPPED,
    "unsure": [
        {"text": "Whether you want to hear about small fixes it made overnight, or only the ones that changed something you use.",
         "beliefs": [{"id": "um-a104", "title": "When nobody is around to ask, you would rather it decide and say so than wait."}],
         "moments": [_m(14, "2026-12-05T09:00:00Z", "ok", situation="A morning summary of eleven small fixes")]},
        {"text": "Whether 'later' from you means this week or whenever it gets round to it.", "beliefs": [],
         "moments": []},
    ],
    "foresight": {"total": 30, "same": 22, "partly": 5, "different": 3, "recent": [
        {"at": "2026-12-12T03:30:00Z", "situation": "A lesson about restarting a service by hand",
         "guessed": "You would keep it", "did": "You kept it", "verdict": "same",
         "why": "It matched how you handled the same service before."},
        {"at": "2026-12-11T03:30:00Z", "situation": "Turning on a new background check",
         "guessed": "You would want it on at once", "did": "You turned it on for one project first",
         "verdict": "different",
         "why": "It missed that you try new checks small before you trust them everywhere."},
        {"at": "2026-12-10T03:30:00Z", "situation": "Rewording a rule about commit messages",
         "guessed": "You would accept the shorter wording", "did": "You accepted it and added an example",
         "verdict": "partly", "why": "Right direction; it did not expect the example."},
    ]},
    "talk": [
        {"at": "2026-12-13T21:00:00Z", "question": "Why do you think I prefer small changes?",
         "answer": "Mostly from what you said when reviewing pull requests in November.\n\nThe parser rewrite "
                   "is the clearest time you went the other way.", "about": "um-a101"},
        {"at": "2026-12-12T20:00:00Z", "question": "What do you use this for?",
         "answer": "To decide, at night, the way you would.", "about": None},
        {"at": "2026-12-10T20:00:00Z", "question": "Do I like long reports?",
         "answer": "Not much. You read the first lines.", "about": None},
        {"at": "2026-12-01T20:00:00Z", "question": "Have I changed my mind about reviews?",
         "answer": "Yes, once.", "about": None},
    ],
}


def user_model() -> dict:
    return copy.deepcopy(USER_MODEL)
