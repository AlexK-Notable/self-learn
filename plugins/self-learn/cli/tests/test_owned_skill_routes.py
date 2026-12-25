"""SK2 (S-107) -- routes into skills self-learn owns
(skill-writing plan D5 and D7; §4.1 row SK2, tests (a)-(f); §1.3 fact 1).

What changed, in plain words:

- The steward and the overseer may route or reroute a lesson into
  ``new-skill:<name>`` only when ``<name>`` is a skill self-learn owns (a
  live row in the ledger's ``owned-skills.yaml``) and that skill is deployed.
  Before this, nothing in the batch refused such a route, so a steward sheet
  scaffolded a brand-new skill in the skills root (plan §1.3 fact 1, read in
  ``batch._dispatch`` on 2026-10-31: only the shelf and the hook were
  refused there). ``self-learn skill write`` is now the only way an agent
  creates a skill.
- ``reroute`` (RER4) admits ``new-skill:<name>`` for an owned skill, for
  anyone: the lesson's old line comes out and its new one goes into the
  skill's managed section in one motion.
- A person's ``route --dest new-skill:<name>`` still scaffolds, and now also
  links ``~/.claude/skills/<name>`` itself; the "run ./install.sh" note is
  gone. No route ever scaffolds over an owned skill whose files are missing.

Every scenario uses ``test_skill_write``'s scratch environment: a ledger, a
skills root with a marketplace, and a scratch ``~/.claude``
(``SELF_LEARN_CLAUDE_DIR``). An owned skill is made by SK1's own
``skill_writer.write``. No model is called.

Red on master: ``self_learn.skill_writer`` and ``self_learn.skill_registry``
do not exist there, so the module fails at import. With only SK1 merged
(the base this lane was built on), (a) is red because the steward's route
scaffolds ``fresh``, (c) because RER4 refuses the reroute, and (e) because
no link is made and the install.sh note prints.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from _test_platform import is_folder_link
from self_learn import batch, cli, compiled, gitops, ledger_ops, skill_registry, skill_writer, steward, verbs
from self_learn.ledger_ops import create_record, find_record_path
from self_learn.records import Record
from support import commit_all, git, last_verb_sha, make_behavior
from test_skill_write import NAME, Env
from test_steward import _dump_yaml
from test_steward_refusals import _case
from test_u3b_steward_authority import _record_case

AGENTS = ("steward", "overseer")
RID = "lrn-5c2a0001"
RID2 = "lrn-5c2a0002"
RID3 = "lrn-5c2a0003"
FRESH = "fresh-skill"


@pytest.fixture
def env(tmp_path, monkeypatch) -> Env:
    return Env(tmp_path, monkeypatch)


def _record(home: Path, rid: str) -> Record:
    return Record.from_path(find_record_path(home, rid))


def _pending(env: Env, rid: str, *, scope: str = "skill:s", project: bool = False) -> None:
    create_record(
        env.home,
        make_behavior(scope=scope, record_id=rid, trigger=f"About to touch {rid} live."),
        project_path=env.root if project else None,
    )
    commit_all(env.home, f"seed {rid}")


def _sheet(tmp_path: Path, items: list[dict], case: str | None = None) -> batch.Sheet:
    path = tmp_path / f"sheet-{len(list(tmp_path.glob('sheet-*.yaml')))}.yaml"
    body: dict = {"version": 1, "items": items}
    if case is not None:
        body["case"] = case
    _dump_yaml(path, body)
    return batch.load_sheet(path)


def _owned(env: Env) -> str:
    """SK1 deploys an owned skill; returns its authored sha256 as deployed."""
    result = env.write()
    assert result.ok, result.problems
    assert skill_registry.load(env.home).is_owned(NAME)  # control: it IS owned
    sha = skill_writer.deployed_authored_sha256(env.home, NAME)
    assert sha is not None
    return sha


def _untouched(env: Env) -> tuple:
    """What a refused route must leave as it was: the ledger's last verb
    commit, the skills root, the links, and no plugin folder for FRESH."""
    links = sorted(p.name for p in (env.claude / "skills").iterdir())
    return (
        last_verb_sha(env.home), env.head(env.root), env.status(env.root), links,
        env.plugin_dir(FRESH).exists(),
    )


def _marketplace_names(env: Env) -> list[str]:
    return [p["name"] for p in json.loads(env.marketplace.read_text(encoding="utf-8"))["plugins"]]


def test_the_rule_is_one_constant_naming_the_two_agents():
    assert batch.NEW_SKILL_OWNED_ONLY_ACTORS == frozenset({"steward", "overseer"})
    assert "human" not in batch.NEW_SKILL_OWNED_ONLY_ACTORS
    assert batch.NEW_SKILL_OWNED_ONLY_ACTORS <= verbs.ROUTING_BY_VALUES


# ============================================ (a) an agent never scaffolds


@pytest.mark.parametrize("actor", AGENTS)
def test_a_an_agent_route_into_a_skill_self_learn_does_not_own_is_refused_and_scaffolds_nothing(
    env, tmp_path, actor
):
    _pending(env, RID)
    sheet = _sheet(tmp_path, [{"id": RID, "verb": "route", "dest": f"new-skill:{FRESH}"}])
    before = _untouched(env)

    preview = batch.dry_run(env.home, sheet, actor=actor)
    result = batch.run(env.home, sheet, no_push=True, actor=actor)

    refused, previewed = result.items[0], preview.items[0]
    assert (refused.state, refused.kind) == ("refused", "bad-line"), refused.detail
    assert (previewed.state, previewed.kind) == ("would-refuse", "bad-line")
    assert refused.detail == previewed.detail  # one sentence, run and preview alike
    assert f"new-skill:{FRESH} is refused for the {actor}" in (refused.detail or "")
    assert "not a skill self-learn owns" in (refused.detail or "")
    assert "`self-learn skill write`" in (refused.detail or "")
    assert steward._KIND_ACTIONS[refused.kind] == "return"  # sent back to choose again
    assert _record(env.home, RID).status == "pending"
    assert _untouched(env) == before
    assert not env.plugin_dir(FRESH).exists()
    assert FRESH not in _marketplace_names(env)
    assert not env.link(FRESH).exists() and not is_folder_link(env.link(FRESH))

    # positive control: a person's same sheet scaffolds the skill (D5)
    applied = batch.run(env.home, sheet, no_push=True)
    assert applied.items[0].state == "applied", applied.items[0].detail
    assert env.skill_md(FRESH).is_file()
    assert f"*({RID})*" in env.skill_md(FRESH).read_text(encoding="utf-8")
    assert FRESH in _marketplace_names(env)


@pytest.mark.parametrize("actor", AGENTS)
def test_a_a_lines_own_by_does_not_lift_it(env, tmp_path, actor):
    """The rule reads the runner's actor, never the line's `by:`."""
    _pending(env, RID)
    before = _untouched(env)
    line = {"id": RID, "verb": "route", "dest": f"new-skill:{FRESH}", "by": "human"}
    result = batch.run(env.home, _sheet(tmp_path, [line]), no_push=True, actor=actor)
    assert (result.items[0].state, result.items[0].kind) == ("refused", "bad-line")
    assert f"is refused for the {actor}" in (result.items[0].detail or "")
    assert _record(env.home, RID).status == "pending"
    assert _untouched(env) == before


@pytest.mark.parametrize("actor", AGENTS)
def test_a_a_nameless_new_skill_keeps_the_verbs_own_refusal_and_its_kind(env, tmp_path, actor):
    """No name, no scaffold: the verb refuses it as before, with the kind
    the steward's runner parks on (`unclassified`) -- the new rule does not
    turn it into a `bad-line`."""
    _pending(env, RID)
    before = _untouched(env)
    line = {"id": RID, "verb": "route", "dest": "new-skill"}
    result = batch.run(env.home, _sheet(tmp_path, [line]), no_push=True, actor=actor)
    assert (result.items[0].state, result.items[0].kind) == ("refused", "unclassified")
    assert "new-skill needs a name" in (result.items[0].detail or "")
    assert "refused for the" not in (result.items[0].detail or "")
    assert _untouched(env) == before


# ============================================== (b) into an owned skill


@pytest.mark.parametrize("actor", AGENTS)
def test_b_an_agent_route_into_an_owned_skill_applies(env, tmp_path, actor):
    authored = _owned(env)
    _pending(env, RID)
    sheet = _sheet(tmp_path, [{"id": RID, "verb": "route", "dest": f"new-skill:{NAME}"}])
    assert f"*({RID})*" not in env.skill_md().read_text(encoding="utf-8")  # control

    preview = batch.dry_run(env.home, sheet, actor=actor)
    result = batch.run(env.home, sheet, no_push=True, actor=actor)

    assert preview.items[0].state == "would-apply", preview.items[0].detail
    assert result.items[0].state == "applied", result.items[0].detail
    record = _record(env.home, RID)
    assert record.status == "routed"
    assert (record.routing or {}).get("destination") == "new-skill"
    assert (record.routing or {}).get("new_skill") == NAME
    assert (record.routing or {}).get("by") == actor
    assert f"*({RID})*" in env.skill_md().read_text(encoding="utf-8")
    assert skill_writer.routed_lessons(env.home, NAME) == [RID]
    # only the managed section moved: the authored text, the stamp and the
    # marketplace are as `skill write` left them
    assert skill_writer.deployed_authored_sha256(env.home, NAME) == authored
    assert _marketplace_names(env).count(NAME) == 1
    assert env.link().resolve() == env.skill_dir().resolve()


# ======================================= (c) a placed lesson rerouted in


def _placed_in_claude_md_with_a_reconsider_case(
    env: Env, tmp_path: Path, actor: str, outcome: str = "route",
) -> str:
    """RID is a skill lesson whose first case (recorded while it was
    pending, the way the pipeline records one) chose `route`; it is placed
    in the skills root's CLAUDE.md; a `kind: reconsider` case by *actor*
    now supersedes that first case. Returns the reconsider case's id."""
    _pending(env, RID)
    setup = tmp_path / "setup"
    setup.mkdir()
    prior = _record_case(env.home, setup, _case([RID], "route", "route"))
    verbs.route(env.home, RID, dest="claude-md", no_push=True)
    assert f"*({RID})*" in (env.root / "CLAUDE.md").read_text(encoding="utf-8")  # control
    reconsider = _case([RID], outcome, outcome)
    reconsider.update(kind="reconsider", supersedes=prior)
    return _record_case(env.home, setup, reconsider, actor=actor)


@pytest.mark.parametrize("actor", AGENTS)
def test_c_an_agent_reroute_of_a_placed_claude_md_lesson_into_an_owned_skill_moves_it(
    env, tmp_path, actor
):
    authored = _owned(env)
    rc = _placed_in_claude_md_with_a_reconsider_case(env, tmp_path, actor)
    claude_md = env.root / "CLAUDE.md"
    sheet = _sheet(tmp_path, [{"id": RID, "verb": "route", "dest": f"new-skill:{NAME}"}], case=rc)

    preview = batch.dry_run(env.home, sheet, actor=actor)
    result = batch.run(env.home, sheet, no_push=True, actor=actor)

    assert preview.items[0].state == "would-apply", preview.items[0].detail
    assert result.items[0].state == "applied", result.items[0].detail
    assert "rerouted (reconsider)" in (result.items[0].detail or "")
    assert f"→ new-skill:{NAME}" in (result.items[0].detail or "")
    record = _record(env.home, RID)
    assert (record.routing or {}).get("destination") == "new-skill"
    assert (record.routing or {}).get("new_skill") == NAME
    displaced = [h for h in record.history if h.get("event") == "routing"]
    assert displaced and displaced[-1]["routing"]["destination"] == "claude-md"
    assert f"*({RID})*" not in claude_md.read_text(encoding="utf-8")  # the old line is out
    assert f"*({RID})*" in env.skill_md().read_text(encoding="utf-8")  # the new one is in
    assert skill_writer.routed_lessons(env.home, NAME) == [RID]
    assert skill_writer.deployed_authored_sha256(env.home, NAME) == authored


@pytest.mark.parametrize("actor", AGENTS)
def test_c_an_agent_reroute_into_a_skill_self_learn_does_not_own_is_still_refused(
    env, tmp_path, actor
):
    rc = _placed_in_claude_md_with_a_reconsider_case(env, tmp_path, actor)
    sheet = _sheet(tmp_path, [{"id": RID, "verb": "route", "dest": f"new-skill:{FRESH}"}], case=rc)
    before = _untouched(env)

    result = batch.run(env.home, sheet, no_push=True, actor=actor)

    assert (result.items[0].state, result.items[0].kind) == ("refused", "bad-line")
    assert (_record(env.home, RID).routing or {}).get("destination") == "claude-md"
    assert f"*({RID})*" in (env.root / "CLAUDE.md").read_text(encoding="utf-8")
    assert _untouched(env) == before


def test_c_a_persons_reroute_into_an_owned_skill_applies_and_into_any_other_new_skill_is_refused(env):
    """RER4 is lifted for owned skills only, for a person as for an agent."""
    _owned(env)
    _pending(env, RID)
    verbs.route(env.home, RID, dest="claude-md", no_push=True)
    before = _untouched(env)

    with pytest.raises(verbs.SheetLineError) as refused:
        verbs.reroute(env.home, RID, dest=f"new-skill:{FRESH}", by="human", no_push=True)
    message = str(refused.value)
    assert "reroute --dest new-skill" in message and "one-motion destination" in message
    assert "not a skill self-learn owns" in message
    assert refused.value.exit_code == 1
    assert _untouched(env) == before

    _pending(env, RID2)
    verbs.route(env.home, RID2, dest=f"new-skill:{NAME}", no_push=True)
    before_region = compiled.region_bytes(env.skill_md().read_text(), "managed")
    assert before_region
    moved = verbs.reroute(env.home, RID, dest=f"new-skill:{NAME}", by="human", no_push=True)
    region = compiled.region_bytes(env.skill_md().read_text(), "managed")
    assert region and region != before_region
    slug = verbs.host_slug(env.home, env.root, scope_kind="skill-root")
    entry = compiled.entry_for(
        compiled.load_record(env.home, slug), compiled.region_key(env.root, env.skill_md())
    )
    assert entry and entry["sha256"] == compiled.sha256_hex(region)
    assert entry["based_on_sha256"] == compiled.sha256_hex(before_region)
    assert moved.commit_message == f"self-learn: reroute {RID} → new-skill:{NAME}"
    assert f"*({RID})*" in env.skill_md().read_text(encoding="utf-8")
    assert f"*({RID})*" not in (env.root / "CLAUDE.md").read_text(encoding="utf-8")
    assert (_record(env.home, RID).routing or {}).get("new_skill") == NAME


# ================================== (d) a project lesson into an owned skill


@pytest.mark.parametrize("actor", AGENTS)
def test_d_a_project_scope_lesson_routes_into_an_owned_skill(env, tmp_path, actor):
    _owned(env)
    _pending(env, RID3, scope="project", project=True)
    assert _record(env.home, RID3).scope == "project"  # control: a project lesson
    sheet = _sheet(tmp_path, [{"id": RID3, "verb": "route", "dest": f"new-skill:{NAME}"}])

    result = batch.run(env.home, sheet, no_push=True, actor=actor)

    assert result.items[0].state == "applied", result.items[0].detail
    assert f"*({RID3})*" in env.skill_md().read_text(encoding="utf-8")
    assert skill_writer.routed_lessons(env.home, NAME) == [RID3]


# ======================== (e) a person's scaffold links itself, no install.sh


def test_e_a_persons_new_skill_route_scaffolds_links_and_prints_no_install_step(
    env, capsys
):
    _pending(env, RID)
    assert not env.link(FRESH).exists()  # control: nothing linked before

    rc = cli.main(["route", RID, "--dest", f"new-skill:{FRESH}", "--no-push"])

    out = capsys.readouterr().out
    assert rc == 0, out
    assert env.skill_md(FRESH).is_file()
    assert FRESH in _marketplace_names(env)
    assert is_folder_link(env.link(FRESH))
    assert env.link(FRESH).resolve() == env.skill_dir(FRESH).resolve()
    assert f"new skill scaffolded at plugins/{FRESH}, linked at" in out
    assert "install.sh" not in out
    # S-110 (SK-G, decision 2): a person's scaffold under a
    # fresh name is self-learn's to maintain from now on (was: not owned, D2)
    assert skill_registry.load(env.home).is_owned(FRESH)
    assert "self-learn maintains it from now on" in out


def test_e_the_route_result_carries_the_link_and_a_second_route_leaves_it(env):
    _pending(env, RID)
    _pending(env, RID2)
    first = verbs.route(env.home, RID, dest=f"new-skill:{FRESH}", no_push=True)
    assert getattr(first.compile_result, "linked", None) == "created"
    assert len(first.post_notes) == 1 and "install.sh" not in first.post_notes[0]
    second = verbs.route(env.home, RID2, dest=f"new-skill:{FRESH}", no_push=True)
    assert getattr(second.compile_result, "linked", None) == "unchanged"
    assert second.post_notes == []  # no scaffold, no note
    assert env.link(FRESH).resolve() == env.skill_dir(FRESH).resolve()


def test_e_a_link_the_route_may_not_make_is_a_warning_and_the_route_stands(env):
    _pending(env, RID)
    squatter = env.link(FRESH)
    squatter.mkdir()
    (squatter / "SKILL.md").write_text("---\nname: x\ndescription: y\n---\n", encoding="utf-8")

    result = verbs.route(env.home, RID, dest=f"new-skill:{FRESH}", no_push=True)

    assert _record(env.home, RID).status == "routed"
    assert env.skill_md(FRESH).is_file()
    assert squatter.is_dir() and not is_folder_link(squatter)  # a person's folder, left alone
    assert getattr(result.compile_result, "linked", None) is None
    assert getattr(result.compile_result, "link_problem", None)
    assert any(f"new skill {FRESH}:" in w and "was not linked" in w for w in result.warnings)
    assert any("NOT linked" in note for note in result.post_notes)


def test_e_a_refused_host_commit_leaves_no_link(env, monkeypatch):
    """The link is made only after the host write stood: a refused commit,
    whose undo takes the fresh scaffold away, leaves no dangling link."""
    _pending(env, RID)
    real_commit = gitops.commit

    def refuse_on_root(repo, message, body=None, paths=None):
        if Path(repo).resolve() == env.root.resolve():
            raise gitops.GitOpsError("simulated: a pre-commit hook said no")
        return real_commit(repo, message, body=body, paths=paths)

    monkeypatch.setattr(gitops, "commit", refuse_on_root)
    result = verbs.route(env.home, RID, dest=f"new-skill:{FRESH}", no_push=True)

    assert any("HOST PHASE FAILED" in w for w in result.warnings)
    assert not env.skill_md(FRESH).exists()
    assert not env.link(FRESH).exists() and not is_folder_link(env.link(FRESH))


# ============================= an owned skill is never scaffolded over


def test_an_owned_skill_whose_files_are_missing_is_refused_to_everyone(env, tmp_path):
    _owned(env)
    _pending(env, RID)
    _pending(env, RID2)
    # control: while the skill is deployed, a person's route into it applies
    verbs.route(env.home, RID2, dest=f"new-skill:{NAME}", no_push=True)
    assert f"*({RID2})*" in env.skill_md().read_text(encoding="utf-8")
    env.skill_md().unlink()
    commit_all(env.root, "the skill's SKILL.md went missing")
    before = last_verb_sha(env.home)

    sheet = _sheet(tmp_path, [{"id": RID, "verb": "route", "dest": f"new-skill:{NAME}"}])
    agent = batch.run(env.home, sheet, no_push=True, actor="steward")
    assert (agent.items[0].state, agent.items[0].kind) == ("refused", "destination-unavailable")
    assert "missing" in (agent.items[0].detail or "")

    with pytest.raises(verbs.DestinationUnavailable, match="never scaffolds"):
        verbs.route(env.home, RID, dest=f"new-skill:{NAME}", no_push=True)

    assert not env.skill_md().exists()  # no seed SKILL.md stood in for the authored one
    assert _record(env.home, RID).status == "pending"
    assert last_verb_sha(env.home) == before

    # a recompile (which resolves with `check_dirty=False`) does not re-seed
    # it either, and names it as an owned skill, not as M3-9's foreign
    # plugin (its folder is still there): RID2 is routed there, so its
    # compile set is not empty
    assert skill_writer.routed_lessons(env.home, NAME) == [RID2]
    result = verbs.recompile(env.home, no_push=True)
    assert not env.skill_md().exists()
    assert any(f"new-skill:{NAME} is a skill self-learn owns" in w for w in result.warnings), (
        result.warnings
    )
    assert not any("foreign authored plugin" in w for w in result.warnings)


def _owned_and_a_later_drifted_target(env: Env) -> Path:
    """Fix round 1 (2026-10-31) setup: RID2 is routed into the owned skill,
    RID3 into skill ``s``'s SKILL.md, and RID3's line there is then cut out
    by hand and committed, so a recompile has a real repair to make on a
    target that sorts AFTER the owned skill's. Returns that SKILL.md."""
    _owned(env)
    _pending(env, RID2)
    _pending(env, RID3)
    verbs.route(env.home, RID2, dest=f"new-skill:{NAME}", no_push=True)
    verbs.route(env.home, RID3, dest="skill-md", no_push=True)
    other = env.root / "plugins" / "s-plugin" / "skills" / "s" / "SKILL.md"
    assert f"*({RID3})*" in other.read_text(encoding="utf-8")  # control: placed
    assert str(env.skill_md()) < str(other)  # control: recompile reaches it later
    other.write_text(
        other.read_text(encoding="utf-8").replace(f"*({RID3})*", "*(gone)*"), encoding="utf-8"
    )
    commit_all(env.root, "RID3's line cut out by hand")
    assert f"*({RID3})*" not in other.read_text(encoding="utf-8")  # control: drifted
    return other


def test_a_recompile_skips_an_owned_skill_whose_folder_is_gone_and_repairs_the_rest(env):
    """The whole plugin folder is gone, so M3-9 cannot fire. Before fix
    round 1 the target resolved (`check_dirty=False` skipped SK2's check),
    `_apply_new_skill` raised, and the error escaped `recompile`: no later
    target was repaired, and the steward's recovery recompile raised too.
    Now the owned skill is skipped with SK2's sentence, nothing re-seeds
    it, and the later target is repaired."""
    other = _owned_and_a_later_drifted_target(env)
    shutil.rmtree(env.plugin_dir())
    commit_all(env.root, "the owned skill's whole folder went missing")

    result = verbs.recompile(env.home, no_push=True)

    assert not env.plugin_dir().exists()  # nothing scaffolded in its place
    assert any(
        w.startswith(f"{RID2}:") and f"new-skill:{NAME} is a skill self-learn owns" in w
        for w in result.warnings
    ), result.warnings
    assert f"*({RID3})*" in other.read_text(encoding="utf-8")  # the later target repaired

    # the narrow form the steward's and the overseer's crash recovery uses
    # returns too, and names the refusal for the owned skill's record
    narrow = verbs.recompile(env.home, no_push=True, only_records=[RID2])
    assert any(
        f"new-skill:{NAME} is a skill self-learn owns" in r
        for r in verbs.recompile_refusals(narrow, RID2)
    )


def test_a_refusal_while_recompile_writes_one_git_target_skips_only_that_target(env, monkeypatch):
    """Recompile's git leg catches a `VerbError` from the write (fix round
    1): it costs that target alone. `_apply_target` is made to refuse the
    owned skill's write, as `_apply_new_skill`'s last-stop guard would for a
    SKILL.md that went missing after the target was resolved."""
    other = _owned_and_a_later_drifted_target(env)
    real_apply = verbs._apply_target

    def refuse_the_owned_skill(home, spec, *args, **kwargs):
        if spec.destination == "new-skill":
            raise verbs.DestinationUnavailable("simulated: refused while writing")
        return real_apply(home, spec, *args, **kwargs)

    monkeypatch.setattr(verbs, "_apply_target", refuse_the_owned_skill)
    result = verbs.recompile(env.home, no_push=True)

    skipped = [e for e in result.entries if e.skipped and "simulated" in e.skipped]
    assert len(skipped) == 1
    assert Path(skipped[0].target).resolve() == env.skill_md().resolve()
    assert any("simulated: refused while writing" in w for w in result.warnings)
    assert f"*({RID3})*" in other.read_text(encoding="utf-8")  # the later target repaired
    assert env.skill_md().is_file()  # the owned skill itself left as it was


def test_an_unreadable_registry_refuses_an_agent_route_as_needs_person(env, tmp_path):
    _pending(env, RID)
    (env.home / skill_registry.REGISTRY_FILENAME).write_text("skills: [not, a, map\n", encoding="utf-8")
    commit_all(env.home, "a damaged registry")
    with pytest.raises(skill_registry.SkillRegistryError):  # control: it does not load
        skill_registry.load(env.home)
    sheet = _sheet(tmp_path, [{"id": RID, "verb": "route", "dest": f"new-skill:{FRESH}"}])

    result = batch.run(env.home, sheet, no_push=True, actor="overseer")

    assert (result.items[0].state, result.items[0].kind) == ("refused", "needs-person")
    assert skill_registry.REGISTRY_FILENAME in (result.items[0].detail or "")
    assert not env.plugin_dir(FRESH).exists()


# =============================================== (f) control: skill-md


@pytest.mark.parametrize("actor", AGENTS)
def test_f_control_an_agents_skill_md_route_is_unchanged(env, tmp_path, actor):
    _owned(env)  # an owned skill exists, and changes nothing for a linked one
    _pending(env, RID)
    skill_md = env.root / "plugins" / "s-plugin" / "skills" / "s" / "SKILL.md"
    sheet = _sheet(tmp_path, [{"id": RID, "verb": "route", "dest": "skill-md"}])
    assert batch.dry_run(env.home, sheet, actor=actor).items[0].state == "would-apply"
    result = batch.run(env.home, sheet, no_push=True, actor=actor)
    assert result.items[0].state == "applied", result.items[0].detail
    assert (_record(env.home, RID).routing or {}).get("destination") == "skill-md"
    assert f"*({RID})*" in skill_md.read_text(encoding="utf-8")
    # ... and the new rule is live on this fixture and this actor
    _pending(env, RID2)
    other = _sheet(tmp_path, [{"id": RID2, "verb": "route", "dest": f"new-skill:{FRESH}"}])
    assert batch.run(env.home, other, no_push=True, actor=actor).items[0].state == "refused"


def test_the_ledger_is_never_written_by_a_refused_preview(env, tmp_path):
    _pending(env, RID)
    sheet = _sheet(tmp_path, [{"id": RID, "verb": "route", "dest": f"new-skill:{FRESH}"}])
    head = git(env.home, "rev-parse", "HEAD").stdout
    status = env.status(env.home)
    assert batch.dry_run(env.home, sheet, actor="steward").items[0].state == "would-refuse"
    assert git(env.home, "rev-parse", "HEAD").stdout == head
    assert env.status(env.home) == status
    assert ledger_ops.find_record_path(env.home, RID).parent.name == "pending"


# ===================== SK-D (S-110): the last lesson leaves a skill


def test_sk_d_1_the_last_lesson_leaving_an_owned_skill_leaves_an_empty_section(env, capsys):
    from self_learn.compilers import BEGIN_MARKER, END_MARKER

    _owned(env)
    _pending(env, RID)
    verbs.route(env.home, RID, dest=f"new-skill:{NAME}", no_push=True)
    text = env.skill_md().read_text(encoding="utf-8")
    assert f"({RID})" in text[text.index(BEGIN_MARKER):text.index(END_MARKER)]  # control
    capsys.readouterr()

    rc = cli.main(["retire", RID, "--covered-by", "claude-md:user", "--no-push"])

    captured = capsys.readouterr()
    assert rc == 0, captured.err
    assert "HOST PHASE FAILED" not in captured.err and "nothing to compile" not in captured.err
    text = env.skill_md().read_text(encoding="utf-8")
    section = text[text.index(BEGIN_MARKER):text.index(END_MARKER) + len(END_MARKER)]
    assert RID not in section and "lrn-" not in section
    assert env.status(env.root) == ""  # the empty section was committed


def test_sk_d_2_with_the_folder_gone_and_no_lesson_left_nothing_is_written(env, capsys):
    _pending(env, RID)
    assert cli.main(["route", RID, "--dest", f"new-skill:{FRESH}", "--no-push"]) == 0
    assert env.skill_md(FRESH).is_file()  # control: a person's scaffold
    git(env.root, "rm", "-r", "-q", f"plugins/{FRESH}")
    git(env.root, "commit", "-q", "-m", "a person removed the skill")
    head = env.head(env.root)
    capsys.readouterr()

    rc = cli.main(["retire", RID, "--covered-by", "claude-md:user", "--no-push"])

    captured = capsys.readouterr()
    assert rc == 0, captured.err
    assert "HOST PHASE FAILED" not in captured.err
    assert not env.plugin_dir(FRESH).exists()
    assert env.head(env.root) == head
    assert _record(env.home, RID).status != "routed"


# ============ SK-G (S-110): a person's scaffold becomes owned


def _stamp_of(path: Path) -> dict | None:
    from self_learn.skill_scaffold import SKILL_RUNNER_METADATA_KEY, _read_frontmatter

    front = _read_frontmatter(path.read_text(encoding="utf-8"))
    assert front.mapping is not None
    meta = front.mapping.get("metadata")
    return meta.get(SKILL_RUNNER_METADATA_KEY) if isinstance(meta, dict) else None


def _registry_bytes(env: Env) -> bytes | None:
    path = env.home / skill_registry.REGISTRY_FILENAME
    return path.read_bytes() if path.exists() else None


def test_sk_g_1_a_persons_first_route_into_a_fresh_name_leaves_an_owned_stamped_skill(env):
    _pending(env, RID)
    assert env.row(FRESH) is None  # control: no row before

    result = verbs.route(env.home, RID, dest=f"new-skill:{FRESH}", no_push=True)

    assert result.warnings == [], result.warnings
    row = env.row(FRESH)
    assert row is not None and row["status"] == "live" and row["plugin"] == f"plugins/{FRESH}"
    assert row["created"]["case"] is None and row["created"]["by"] == "human"
    assert row["last_write"]["case"] is None and row["last_write"]["by"] == "human"
    # the row records exactly what is deployed, so no write reads it as a hand edit
    assert row["last_write"]["authored_sha256"] == skill_writer.authored_sha256_at(env.root, FRESH)
    stamp = _stamp_of(env.skill_md(FRESH))
    assert stamp == {"authored_by": "human", "case": None, "created": row["created"]["at"],
                     "reference_pack": skill_writer.REFERENCE_VERSION}
    assert getattr(result.compile_result, "owned", None) is True
    assert env.status(env.root) == ""  # the stamped seed was committed with the scaffold
    # and the overseer may now write its text: the lesson's line stays in the managed section
    written = env.write(skill_writer.draft_view(skill_writer.deployed_files(env.home, FRESH) or {}),
                        name=FRESH)
    assert written.ok, written.problems
    assert f"({RID})" in env.skill_md(FRESH).read_text(encoding="utf-8")


def test_sk_g_2_a_second_route_into_it_changes_no_row(env):
    _pending(env, RID)
    _pending(env, RID2)
    verbs.route(env.home, RID, dest=f"new-skill:{FRESH}", no_push=True)
    assert env.row(FRESH) is not None  # control: the first route owned it
    before = _registry_bytes(env)

    second = verbs.route(env.home, RID2, dest=f"new-skill:{FRESH}", no_push=True)

    assert _registry_bytes(env) == before
    assert getattr(second.compile_result, "owned_stamp", "x") is None
    assert f"({RID2})" in env.skill_md(FRESH).read_text(encoding="utf-8")


def test_sk_g_3_control_a_route_into_an_existing_unowned_skill_leaves_the_registry_alone(env):
    """A skill self-learn scaffolded for a person before SK-G (a managed
    section, no stamp, no row) stays the person's."""
    from self_learn.compilers import BEGIN_MARKER, END_MARKER

    _pending(env, RID)
    folder = env.skill_dir(FRESH)
    folder.mkdir(parents=True)
    (env.plugin_dir(FRESH) / ".claude-plugin").mkdir()
    (env.plugin_dir(FRESH) / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": FRESH, "description": "a person's skill"}) + "\n", encoding="utf-8"
    )
    (folder / "SKILL.md").write_text(
        f"---\nname: {FRESH}\ndescription: a person's skill\n---\n\n# {FRESH}\n\n"
        f"{BEGIN_MARKER}\n{END_MARKER}\n",
        encoding="utf-8",
    )
    commit_all(env.root, "a person's own skill")
    before = _registry_bytes(env)

    result = verbs.route(env.home, RID, dest=f"new-skill:{FRESH}", no_push=True)

    assert _record(env.home, RID).status == "routed"
    assert f"({RID})" in env.skill_md(FRESH).read_text(encoding="utf-8")  # control: it routed
    assert _registry_bytes(env) == before
    assert _stamp_of(env.skill_md(FRESH)) is None
    assert not getattr(result.compile_result, "owned", False)


def test_sk_g_4_an_agents_route_makes_it_owned_by_agent(env):
    from self_learn import attribution

    _pending(env, RID)
    with attribution.process("agent"):
        result = verbs.route(env.home, RID, dest=f"new-skill:{FRESH}", no_push=True)

    assert result.warnings == [], result.warnings
    row = env.row(FRESH)
    assert row is not None and row["created"] == {
        "at": row["created"]["at"], "case": None, "by": "agent",
    }
    assert (_stamp_of(env.skill_md(FRESH)) or {}).get("authored_by") == "agent"
    body = git(env.home, "log", "-1", "--format=%B", "--", skill_registry.REGISTRY_FILENAME).stdout
    assert "By: agent" in body


def test_sk_g_5_a_vetoed_name_is_scaffolded_as_the_persons_and_not_owned(env):
    _pending(env, RID)
    env.veto(FRESH)
    before = _registry_bytes(env)

    verbs.route(env.home, RID, dest=f"new-skill:{FRESH}", no_push=True)

    assert env.skill_md(FRESH).is_file()  # control: the scaffold happened
    assert _registry_bytes(env) == before
    assert _stamp_of(env.skill_md(FRESH)) is None


def test_sk_g_6_a_failed_registry_write_is_a_warning_and_the_route_stands(env, monkeypatch):
    _pending(env, RID)

    def refuse(*args, **kwargs):
        raise skill_registry.SkillRegistryError("simulated: the registry write failed")

    monkeypatch.setattr(skill_registry, "with_update", refuse)
    result = verbs.route(env.home, RID, dest=f"new-skill:{FRESH}", no_push=True)

    assert _record(env.home, RID).status == "routed"
    assert env.skill_md(FRESH).is_file()
    assert any(f"new skill {FRESH}: its registry row was not added" in w for w in result.warnings)
    assert not getattr(result.compile_result, "owned", True)
    assert not any("self-learn maintains it" in note for note in result.post_notes)


def test_sk_g_7_a_persons_edit_of_a_route_scaffold_shows_phase_b_a_real_diff(env, tmp_path):
    """Gate r1 finding 4: an SK-G skill's last write is the route's scaffold
    commit (it has no ``skill write`` commit), so a person's later edit is
    shown to phase B as a diff against it, and a removed one could be
    restored from it. The diff header says "no case", never ``None``."""
    from self_learn.overseer import skills as overseer_skills

    _pending(env, RID)
    verbs.route(env.home, RID, dest=f"new-skill:{FRESH}", no_push=True)
    row = env.row(FRESH)
    assert row is not None  # control: the route owned it
    scaffold = skill_writer.files_at_last_write(env.home, FRESH, row)
    assert scaffold is not None
    assert scaffold["SKILL.md"] == env.skill_md(FRESH).read_text(encoding="utf-8")
    path = env.skill_md(FRESH)
    path.write_text(path.read_text(encoding="utf-8") + "\nA line the person adds.\n", encoding="utf-8")
    commit_all(env.root, "a person edits the scaffold")

    stage = tmp_path / "stage"

    def write(_stage, target, text):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    overseer_skills.stage_phase_b(
        env.home, stage, [], overseer_skills.writing_state(env.home), write,
    )

    diff = (stage / overseer_skills.OWNED_DIR / FRESH / overseer_skills.DIFF_FILE).read_text(
        encoding="utf-8"
    )
    assert "no diff can be shown" not in diff
    assert "+A line the person adds." in diff
    assert f"wrote {FRESH} (no case)" in diff and "None" not in diff
    # a stamp that is not the row's is not taken for the scaffold
    other = {**row, "created": {**row["created"], "at": "2020-01-01T00:00:00Z"}}
    assert skill_writer.files_at_last_write(env.home, FRESH, other) is None


def test_existing_new_skill_refuses_a_committed_managed_edit(env):
    _owned(env)
    _pending(env, RID)
    verbs.route(env.home, RID, dest=f"new-skill:{NAME}", no_push=True)
    path = env.skill_md()
    original = path.read_text()
    assert RID in original
    edited = original.replace(RID, "owner edit")
    path.write_text(edited)
    commit_all(env.root, "edit the managed section")
    _pending(env, RID2)
    with pytest.raises(verbs.DirtyTargetError, match="edited"):
        verbs.route(env.home, RID2, dest=f"new-skill:{NAME}", no_push=True)
    assert path.read_text() == edited
    assert _record(env.home, RID2).status == "pending"


@pytest.mark.parametrize("placement", ["skill", "rules", "shelf"])
def test_reconsider_route_compares_the_whole_placement(env, tmp_path, placement):
    _pending(env, RID, scope="project", project=True)
    decision = _case([RID], "route", "route", scope="project")
    prior = _record_case(env.home, tmp_path, decision)
    old_paths = new_paths = None
    actor = "steward"
    if placement == "skill":
        _owned(env)
        assert env.write(name=FRESH).ok
        old, new = f"new-skill:{NAME}", f"new-skill:{FRESH}"
        target = env.skill_md(FRESH)
    elif placement == "rules":
        for name in ("old.txt", "new.txt"):
            (env.root / name).touch()
        commit_all(env.root, "seed files for rules globs")
        old = new = "claude-md:rules:topic"
        old_paths, new_paths = ["old.txt"], ["new.txt"]
        target = env.root / ".claude/rules/topic.md"
    else:
        directory = env.root / "references"
        directory.mkdir(exist_ok=True)
        (directory / "old.md").write_text("# Shelf\n")
        commit_all(env.root, "seed named shelf")
        old, new = "reference:old.md", "reference"
        target = directory / "LEARNINGS.md"
        actor = "human"  # the steward cannot choose a shelf
    verbs.route(env.home, RID, dest=old, rules_paths=old_paths, no_push=True)
    reconsider = _record_case(env.home, tmp_path, dict(decision, kind="reconsider", supersedes=prior))
    line = {"id": RID, "verb": "route", "dest": new}
    if new_paths:
        line["rules_paths"] = new_paths
    sheet = _sheet(tmp_path, [line], case=reconsider)

    moved, = batch.run(env.home, sheet, actor=actor, no_push=True).items
    assert moved.state == "applied", moved.detail
    assert RID in target.read_text()
    if new_paths:
        assert _record(env.home, RID).routing["rules_paths"] == new_paths
    replay, = batch.run(env.home, sheet, actor=actor, no_push=True).items
    assert replay.state == "already-applied"
    if placement == "shelf":
        explicit = _sheet(tmp_path, [dict(line, dest="reference:LEARNINGS.md")], case=reconsider)
        assert batch.classify(env.home, explicit[0])
        refused, = batch.run(env.home, explicit, actor="steward", no_push=True).items
        assert (refused.state, refused.kind) == ("refused", "bad-line")
        assert "reference shelf is refused for the steward" in refused.detail


def test_reconsider_defer_checkpoints_the_host_result_before_the_next_line(env, tmp_path):
    case = _placed_in_claude_md_with_a_reconsider_case(env, tmp_path, "steward", "defer")
    _pending(env, RID2)
    target = env.root / "CLAUDE.md"
    assert RID in target.read_text()
    sheet = _sheet(tmp_path, [{"id": RID, "verb": "defer"},
                              {"id": RID2, "verb": "reject"}], case=case)
    checkpoints = []

    def checkpoint(partial):
        item = partial.items[-1]
        checkpoints.append((item.id, item.evidence, _record(env.home, RID2).status,
                            RID in target.read_text()))
        return {"state": "ok"}

    result = batch.run(
        env.home, sheet, no_push=True, actor="steward",
        continuation=batch.BatchContinuation("run-apply", case, sheet.sheet_digest, {}),
        checkpoint=checkpoint,
    )
    assert [i.state for i in result.items] == ["applied", "applied"]
    assert checkpoints[0] == (RID, "host result returned by defer", "pending", False)
    assert _record(env.home, RID).status == "deferred"
