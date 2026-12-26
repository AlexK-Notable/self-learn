"""What a job or a second click may not end (S-NEXT-model-guards).

What would hurt: a conclusion in the person's own words, or one they have open
in a draft, that a job folds into another; or an old answer to a case that is
carried out again after they said otherwise."""

from __future__ import annotations

import pytest

from self_learn import user_model
from self_learn.portrait import page
from test_portrait import home, seed  # noqa: F401  (home is a fixture)
from test_portrait_fit import add, held
from test_portrait_misses_guards import draft

#: The two ways an update can say that one conclusion goes into another.
SPELLINGS = [lambda into: {"consolidated_into": into}, lambda into: {"changed_condition": f"consolidated-into:{into}"},
             lambda into: {"contrary": f" consolidated-into:{into}"}]
IDS = ["its own field", "as a changed condition", "as contrary evidence"]


@pytest.mark.parametrize("by", ["overseer", "steward"])
@pytest.mark.parametrize("spelled", SPELLINGS, ids=IDS)
def test_no_job_folds_a_line_they_have_in_a_draft_into_another(home, by, spelled):  # noqa: F811
    mine, other = (user_model.add_entry(home, container="C", title=title, because="x", source="system-reading", ref="x", statements=["stmt-1"], by="steward")
                   for title in ("You sew", "You bind"))
    draft(home, mine, days=30)  # however old it is
    with pytest.raises(user_model.UserModelError, match="open draft"):
        user_model.lapse_entry(home, mine, by=by, **spelled(other))
    assert held(home, mine)["status"] == "CURRENT"
    user_model.lapse_entry(home, other, by=by, **spelled(mine))  # what nobody has open goes as before
    assert held(home, other)["changed_condition"] == f"consolidated-into:{mine}"


@pytest.mark.parametrize("spelled", SPELLINGS, ids=IDS)
def test_a_put_back_does_not_end_what_another_line_went_into(home, spelled):  # noqa: F811
    """The free spelling left ``rewrote`` standing, so the put-back took the other line with it."""
    a, b = seed(home, 2)
    old, new, other = add(home, a, title="You sew"), add(home, a, title="You sew by hand"), add(home, b, title="You tape")

    def reworded(containers):
        user_model.lapsed(user_model._find(containers, old)[1], f"consolidated-into:{new}")
        user_model._find(containers, new)[1]["rewrote"] = old

    user_model.revise(home, reworded, by="distiller", message="seed")
    user_model.lapse_entry(home, other, by="overseer", **spelled(new))
    page.restore(home, old)
    assert held(home, new)["status"] == held(home, old)["status"] == "CURRENT"


@pytest.mark.parametrize("writer", ["steward", "agent", None])
@pytest.mark.parametrize("by", ["overseer", "steward"])
@pytest.mark.parametrize("spelled", SPELLINGS, ids=IDS)
def test_no_job_folds_their_own_words_into_another_whoever_wrote_them_down(home, by, writer, spelled):  # noqa: F811
    own = user_model.add_entry(home, container="A", title="I sew every book", because="they said so", source="own-words", ref="stmt-1",
                               recorded_by=writer, by="steward")
    other = add(home, *seed(home, 1), title="You bind")
    with pytest.raises(user_model.UserModelError, match="own words"):
        user_model.lapse_entry(home, own, by=by, **spelled(other))
    assert held(home, own)["status"] == "CURRENT"
    user_model.lapse_entry(home, own, by=by, contrary="They glue every book now.")  # a reason of its own, as §3a.4 allows
    assert held(home, own)["status"] == "LAPSED"
