"""A made-up ``user-model`` read for the "You" page's tests and screenshots.

Everything here is invented: a gardener who does not exist, their beds and their
words. Nothing in it may be taken from, or retell, what a real person said.
"""

from __future__ import annotations

import copy


def _m(n, at, quote=None, *, situation, project="allotment", mood="plain", picked=None, shows=None):
    return {"id": f"mo-{n:08x}", "at": at, "project": project, "quote": quote, "picked": picked,
            "situation": situation, "shows": shows or "how they weigh sun against shade", "mood": mood}


def _b(n, title, because, *, limits=None, moments=(), against=(), yields_to=(), standing="unreviewed",
       strength="Seen in six conversations over the last two months.", used=0, recent=(),
       more=0, about="work", held_since="2026-05-18", lapsed_at=None, dropped_because=None):
    return {"id": f"um-{n:04x}", "r": n, "title": title, "because": because, "limits": limits,
            "yields_to": list(yields_to), "about": about, "strength": strength, "standing": standing,
            "moments": list(moments), "more_moments": more, "against": list(against),
            "used": {"count": used, "recent": [{"case": c, "date": d} for c, d in recent]},
            "held_since": held_since, "lapsed_at": lapsed_at, "dropped_because": dropped_because}


PRINCIPLES = [
    _b(0xa101, "You would rather water at dawn than in the evening.",
       "On most dry days this summer the hose was out before breakfast.",
       limits="Except when frost is forecast, because wet leaves freeze.",
       moments=[_m(1, "2026-07-06T14:05:00Z", "The lower beds were dry by nine, so I did them at six today.",
                   situation="A hot week in the lower beds"),
                _m(2, "2026-07-23T22:40:00Z", "dawn.", situation="Choosing an hour for the sprinkler", mood="tired"),
                _m(3, "2026-08-04T09:12:00Z", situation="Asked when the new hose should run",
                   picked="Before breakfast")],
       against=[_m(4, "2026-06-17T16:30:00Z",
                   "I watered at dusk after all. The lettuces were lying flat on the ground.",
                   situation="An afternoon of thirty-four degrees", mood="frustrated")],
       more=4, used=7, recent=[("case-70d1e5a9", "2026-08-20"), ("case-b38c02f6", "2026-08-13")]),
    _b(0xa102, "You plant beans beside the sweetcorn and keep them away from the onions.",
       "Three springs in a row the onions moved to the far bed.",
       limits="Except in the raised bed, which has room for one row only.",
       moments=[_m(5, "2026-07-14T11:00:00Z",
                   "The beans climbed the corn by July and the wind did them no harm. The row beside the onions "
                   "stayed knee-high and yellow all summer, and in August I pulled it out to make room for chard.",
                   situation="Comparing the two rows of beans", project="greenhouse"),
                _m(6, "2026-08-02T08:45:00Z", "Ha, the onions have won again.",
                   situation="Counting pods by the fence", mood="joking")],
       yields_to=[{"id": "um-a101", "title": "You would rather water at dawn than in the evening."}],
       used=3, recent=[("case-4fe6917b", "2026-08-24")]),
    _b(0xa103, "You care more for early tomatoes than for heavy ones.",
       "The big striped ones made way for the small ones that ripen in June.",
       moments=[_m(7, "2026-06-27T19:20:00Z", "Are those ripe, or only red?",
                   situation="The first tomatoes of the year", mood="unsure")],
       standing="confirmed", used=12, recent=[("case-d95a3c18", "2026-08-27")]),
    _b(0xa104, "You leave the far corner wild for the bees.",
       "The nettles there have stood uncut since the second spring.",
       limits="Except along the path, around the gate and under the neighbour's fence.",
       moments=[_m(8, "2026-07-19T17:10:00Z", "Somebody has mown the thistles, and there were nine kinds of bee on them.",
                   situation="The corner after the hedge was cut", mood="frustrated")]),
    _b(0xa105, "You save every jar for the jam to come.",
       "The shelf in the shed holds forty, and in autumn you put up another.",
       moments=[_m(9, "2026-08-09T10:00:00Z", "Plums this time, with the lids from the honey.",
                   situation="A Sunday with two buckets of plums", mood="warm")]),
    _b(0xa106, "You grow dahlias for their colour and forget their names.",
       "Three different ones were all called the red one.", standing="yours",
       moments=[_m(10, "2026-09-05T13:30:00Z", "The red one by the gate.", situation="Sorting tubers for the winter")]),
]

GROUPS = [
    {"about": "pace", "label": "Through the year", "items": [
        _b(0xb201, "You sow peppers in January, long before there is light for them.",
           "The windowsill was full by the second week of the year.",
           strength="Seen across most of the last three months.",
           moments=[_m(11, "2026-09-02T18:40:00Z", "The peppers took the whole sill again, and my back knows it.",
                       situation="Clearing the sill above the radiator", mood="tired")]),
        _b(0xb202, "You pick currants in the rain and dry them on the stove.",
           "Most of the currants came in wet last July.", strength=None),
        _b(0xb203, "You prune the apple tree with the radio on.",
           "The ladder and the radio stood under it on the same three afternoons.",
           moments=[_m(12, "2026-07-29T17:00:00Z", "Half of it is down, and the brass band is still playing.",
                       situation="Summer pruning on the old apple tree")]),
    ]},
    {"about": "code", "label": "Beds and paths", "items": [
        _b(0xb204, "You cover the paths with bark from the old birch.",
           "Two barrows of it went down in March.", about="code"),
        _b(0xb205, "You like the compost to steam in winter.",
           "You turned it twice in the week before the snow.", about="code",
           limits="Except for the small heap by the door, which only takes leaves."),
        _b(0xb206, "You paint the handles of your spades blue.",
           "Both spades and a rake were blue by May.", about="code"),
    ]},
    {"about": "words", "label": "Birds and beasts", "items": [
        _b(0xb207, "You call every robin Walter.", "Two of them were Walter in one week.",
           moments=[_m(13, "2026-07-19T17:12:00Z", "Walter has been at the strawberries.", situation="A hole in the strawberry net",
                       mood="frustrated")], about="words"),
        _b(0xb208, "You put out water for the hedgehog in dry weeks.", "The blue saucer was by the hedge all through August.",
           about="words"),
    ]},
]

YOURS = [
    _b(0xc301, "I eat the first strawberry standing in the bed.",
       "You wrote this on this page.", standing="yours", strength=None, held_since="2026-08-19"),
    _b(0xc302, "Rain counts as a day off.", "You said this in a conversation.",
       standing="yours", strength=None, held_since="2026-06-23"),
]

DROPPED = [
    _b(0xd401, "You want a pond with a fountain.", "Inferred from one visit to a show garden.",
       lapsed_at="2026-08-19", dropped_because="You said you would rather have frogs in a tub.", strength=None),
    _b(0xd402, "You dislike yellow flowers.", "You walked past the marigolds once.", lapsed_at="2026-07-31",
       dropped_because="One walk says little about a colour.", strength=None),
]

USER_MODEL = {
    "state": "ok",
    "portrait": {"at": "2026-08-28T04:10:00Z", "paragraphs": [
        "You grow more than you can eat and hand the rest over the fence, and the whole lane knows your "
        "tomatoes by their stripes.",
        "You like the garden best at first light, with a cup of tea going cold on the wall. A wet spring "
        "does not trouble you, but a late frost keeps you talking for a week.",
        "You laugh at slugs and lose your temper with pigeons. You would sooner sow a second row of "
        "carrots than thin the first.",
    ]},
    "reading": {"through": "2026-08-27", "turns": 4120, "moments": 512, "conversations": 214,
                "problem": None},
    "principles": PRINCIPLES,
    "groups": GROUPS,
    "yours": YOURS,
    "dropped": DROPPED,
    "unsure": [
        {"text": "Whether you want the pears picked while they are hard, or left on the tree until the first ones drop.",
         "beliefs": [{"id": "um-a104", "title": "You leave the far corner wild for the bees."}],
         "moments": [_m(14, "2026-08-21T09:00:00Z", "half of each", situation="A basket of eleven hard pears")]},
        {"text": "Whether 'a few' potatoes means one row or half the bed.", "beliefs": [],
         "moments": []},
    ],
    "foresight": {"total": 30, "same": 22, "partly": 5, "different": 3, "recent": [
        {"at": "2026-08-26T03:30:00Z", "situation": "A place for the new rhubarb crown",
         "guessed": "You would put it by the water butt", "did": "You put it by the water butt", "verdict": "same",
         "why": "The last crown went there too."},
        {"at": "2026-08-25T03:30:00Z", "situation": "Covering the cherries against starlings",
         "guessed": "You would net the whole tree", "did": "You hung old spoons in the branches",
         "verdict": "different",
         "why": "It missed that the net had caught a blackbird last year."},
        {"at": "2026-08-24T03:30:00Z", "situation": "A colour for the shed door",
         "guessed": "You would pick green", "did": "You picked green, with a yellow frame",
         "verdict": "partly", "why": "The door was right; the frame came as a surprise."},
    ]},
    "talk": [
        {"at": "2026-08-27T21:00:00Z", "question": "How did you find out that I water at dawn?",
         "answer": "From the dry weeks of July, above all.\n\nOnly the evening with the flat lettuces "
                   "speaks against it.", "about": "um-a101"},
        {"at": "2026-08-26T20:00:00Z", "question": "What do you know about my pond?",
         "answer": "That there is none, and that you once liked one with a fountain.", "about": None},
        {"at": "2026-08-24T20:00:00Z", "question": "Do I like marigolds?",
         "answer": "Not much. You walked past them.", "about": None},
        {"at": "2026-08-15T20:00:00Z", "question": "Do I still fight the slugs?",
         "answer": "Less, since the hedgehog came.", "about": None},
    ],
}


def user_model() -> dict:
    return copy.deepcopy(USER_MODEL)
