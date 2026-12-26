"""S-160 blind-review regressions. All sessions/files are fake or scratch."""
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest
import test_skill_scripts as original
import test_skill_write as sk1
import test_overseer_skill_build as build
from self_learn import cli, gitops, intents, maintenance, settings, skill_scripts as scripts, skill_writer, verbs
from self_learn.invocation_sdk import backend as sdk
from self_learn.overseer import skills, skill_work_requests as work
from support import git

env = original.env
GOOD = original.GOOD


def active(env, monkeypatch, name='count'):
    original.fake(monkeypatch)
    row = scripts.review(env.home, original.held(env, name=name)['id'], note='test')
    assert row['state'] == 'active', row
    return row


@pytest.mark.parametrize('route', ['audit', 'cli', 'overseer'])
def test_approved_activation_retries_without_spending(env, monkeypatch, route, capsys):
    calls = original.fake(monkeypatch)
    env.skill_md().write_text(env.skill_md().read_text(encoding="utf-8") + '\nUncommitted prose.\n', encoding="utf-8", newline="\n")
    row = scripts.review(env.home, original.held(env)['id'], note='test')
    assert row['state'] == 'approved' and row['activation_error']
    assert cli.main(['skill', 'script', 'list']) == 0
    assert 'activation_error' in capsys.readouterr().out
    git(env.root, 'add', str(env.skill_md()))
    git(env.root, 'commit', '-m', 'user commits prose')
    if route == 'cli':
        assert cli.main(['skill', 'script', 'activate', row['id']]) == 0
    elif route == 'overseer':
        from self_learn.overseer import run
        monkeypatch.setattr(run, '_run', lambda *a, **k: run.RunResult('test', 0, 'test', 0, (), ()))
        run.run(env.home, no_push=True)
    else:
        scripts.audit(env.home)
    assert scripts.get(env.home, row['id'])['state'] == 'active'
    assert len(calls) == 1


def test_new_draft_preserves_active_until_approved_swap(env, monkeypatch):
    old = active(env, monkeypatch)
    new = original.held(env, text=GOOD + 'echo next\n')
    assert scripts.get(env.home, old['id'])['state'] == 'active'
    assert scripts.review(env.home, new['id'], note='upgrade')['state'] == 'active'
    assert scripts.get(env.home, old['id'])['state'] == 'drafted'
    assert original.line() in env.skill_md().read_text(encoding="utf-8")
    assert scripts.audit(env.home) == []
    rejected = original.held(env, text=GOOD + 'echo rejected\n')
    original.fake(monkeypatch, verdict='reject')
    scripts.review(env.home, rejected['id'], note='reject')
    assert scripts.get(env.home, new['id'])['state'] == 'active'


@pytest.mark.parametrize('change', ['skill-link', 'git-failure', 'corrupt-index', 'unreadable-index', 'missing-md'])
def test_integrity_contains_damage_and_keeps_other_work(env, monkeypatch, change):
    row = active(env, monkeypatch)
    folder, clean = env.skill_dir(), env.skill_md().read_text(encoding="utf-8")
    moved = env.tmp / 'moved-original'
    if change == 'skill-link':
        folder.rename(moved)
        folder.symlink_to(moved, target_is_directory=True)
    elif change == 'missing-md':
        env.skill_md().unlink()
    elif change in {'corrupt-index', 'unreadable-index'}:
        (env.home / scripts.INDEX).write_text('{broken', encoding="utf-8", newline="\n")
        assert 'index unreadable' in ' '.join(scripts.review_pending(env.home, 'run-test'))
        if change == 'unreadable-index':
            real_read = Path.read_bytes
            original_inode = (env.home / scripts.INDEX).stat().st_ino
            def unreadable_index(path):
                if path.exists() and path.stat().st_ino == original_inode: raise PermissionError('unreadable index')
                return real_read(path)
            monkeypatch.setattr(Path, 'read_bytes', unreadable_index)
    else:
        (env.home / row['review']['transcript']).write_text('{}\n', encoding="utf-8", newline="\n")
        real = gitops.commit
        def fail(root, *a, **kw):
            if root == env.root: raise gitops.GitOpsError('simulated host failure')
            return real(root, *a, **kw)
        monkeypatch.setattr(gitops, 'commit', fail)
    notices = ' '.join(scripts.audit(env.home))
    if change in {'corrupt-index', 'unreadable-index'}:
        assert 'index unreadable' in notices and scripts.get(env.home, row['id'])['state'] == 'active'
    else:
        assert 'deactivated' in notices and scripts.get(env.home, row['id'])['state'] == 'drafted'
        # The runner reads the ledger's committed state, whatever SKILL.md still says.
        assert '"state": "active"' not in git(env.home, 'show', 'HEAD:' + scripts.INDEX).stdout
    if change == 'skill-link':
        assert (moved / 'SKILL.md').read_text(encoding="utf-8") == clean and folder.is_symlink()  # nothing written through the link
    if change == 'git-failure':
        assert 'still in SKILL.md' in notices
        monkeypatch.setattr(gitops, 'commit', real)
        scripts.audit(env.home)
        assert scripts.BEGIN not in git(env.root, 'show', 'HEAD:' + str(env.skill_md().relative_to(env.root))).stdout
    # A normal compile still returns; no global crash after a malformed index.
    verbs.recompile(env.home, no_push=True)


def test_corrupt_index_does_not_block_unrelated_retirement(env):
    (env.home / scripts.INDEX).write_text('{broken', encoding="utf-8", newline="\n")
    result = skill_writer.retire(env.home, sk1.NAME, case=None, by='human', no_push=True)
    assert result.ok, result


@pytest.mark.parametrize('damage', ['missing', 'changed', 'forged', 'wrong-version'])
def test_transcript_required_for_activation_audit_and_listing(env, monkeypatch, damage):
    row = active(env, monkeypatch)
    transcript = env.home / row['review']['transcript']
    if damage == 'missing':
        transcript.unlink()
    elif damage == 'changed':
        transcript.write_text(transcript.read_text(encoding="utf-8") + '{}\n', encoding="utf-8", newline="\n")
    else:
        records = scripts.rows(env.home)
        if damage == 'forged': records[0]['review']['session'] = 'made-up'
        else: records[0]['review']['version'] = '0' * 64
        (env.home / scripts.INDEX).write_text(json.dumps({'version': 1, 'scripts': records}), encoding="utf-8", newline="\n")
    assert scripts.listed(env.home)[0]['state'] == 'unverified'
    assert 'unverified' in ' '.join(scripts.audit(env.home, enforce=False))
    scripts.audit(env.home)
    assert scripts.BEGIN not in env.skill_md().read_text(encoding="utf-8")


def test_tool_use_rejected_from_real_outcome_field(env, monkeypatch):
    original.fake(monkeypatch)
    real = sdk.SdkBackend.text_session
    def with_tool(self, spec):
        return replace(real(self, spec), tool_events=({'type': 'tool_use', 'name': 'Bash'},))
    monkeypatch.setattr(sdk.SdkBackend, 'text_session', with_tool)
    row = scripts.review(env.home, original.held(env)['id'], note='test')
    assert row['review']['verdict'] == 'no review' and row['state'] == 'drafted'


def test_fenced_verdict_is_accepted(env, monkeypatch):
    original.fake(monkeypatch)
    real = sdk.SdkBackend.text_session
    def fenced(self, spec):
        outcome = real(self, spec)
        text = '```json\n' + outcome.stdout + '\n```'
        messages = tuple({**m, 'text': text} if m['type'] == 'assistant' else m for m in outcome.review_messages)
        return replace(outcome, stdout=text, review_messages=messages)
    monkeypatch.setattr(sdk.SdkBackend, 'text_session', fenced)
    assert scripts.review(env.home, original.held(env)['id'], note='test')['state'] == 'active'


def test_doctor_read_only_and_nightly_enforcement(env, monkeypatch, capsys):
    row = active(env, monkeypatch)
    target = env.skill_md()
    target.write_text(target.read_text(encoding="utf-8").replace(row['usage'], 'hand edit'), encoding="utf-8", newline="\n")
    before = env.head(env.home), env.head(env.root), target.read_bytes(), (env.home / scripts.INDEX).read_bytes()
    cli.main(['doctor', 'settings'])
    assert 'FAIL script-integrity' in capsys.readouterr().out
    assert before == (env.head(env.home), env.head(env.root), target.read_bytes(), (env.home / scripts.INDEX).read_bytes())
    from self_learn import selfcheck
    monkeypatch.setattr(selfcheck, 'unrecorded_targets', lambda _: {})
    monkeypatch.setattr(verbs, 'stale_warn_hooks', lambda _: ([], {}))
    monkeypatch.setattr(verbs, 'pending_warn_hook_placements', lambda _: ([], {}))
    maintenance.run(env.home, env.tmp / 'maintenance-cache')
    assert scripts.get(env.home, row['id'])['state'] == 'active'
    assert row['usage'] in target.read_text(encoding="utf-8") and 'hand edit' not in target.read_text(encoding="utf-8")


def test_the_daily_maintenance_removes_old_script_folders(env, monkeypatch):
    from self_learn import script_box, selfcheck
    monkeypatch.setattr(selfcheck, 'unrecorded_targets', lambda _: {})
    monkeypatch.setattr(verbs, 'stale_warn_hooks', lambda _: ([], {}))
    monkeypatch.setattr(verbs, 'pending_warn_hook_placements', lambda _: ([], {}))
    cache = env.tmp / 'maintenance-cache'
    old = [cache / parent / 'run' for parent in (script_box.OUTPUT_DIR, script_box.PRIVATE_DIR)]
    for folder in old:
        folder.mkdir(parents=True)
        (folder / 'file').write_text('made by a script\n', encoding="utf-8", newline="\n")
    maintenance.run(env.home, cache)
    assert all(folder.exists() for folder in old)  # control: today's folders stay
    monkeypatch.setattr(script_box, 'KEEP_DAYS', -1)
    maintenance.run(env.home, cache)
    assert not any(folder.exists() for folder in old)


@pytest.mark.parametrize('key', ['scripts.reviews_per_day', 'overseer.script_reviews_per_run'])
def test_caps_person_or_grant_only_and_no_env_raise(env, monkeypatch, key):
    entry = settings.by_name(key)
    assert entry.tier == 'C' and entry.env_var is None and not entry.override_channel
    legacy = 'SELF_LEARN_SCRIPT_REVIEWS_PER_DAY' if key.startswith('scripts.') else 'SELF_LEARN_OVERSEER_SCRIPT_REVIEWS_PER_RUN'
    monkeypatch.setenv(legacy, '999')
    # Set only in this isolated process, never export an override to a test command.
    monkeypatch.setenv(settings._override_env_var(key), '999')
    assert settings.resolve_setting(env.home, entry)[0] == entry.default
    monkeypatch.delenv(settings._override_env_var(key))
    monkeypatch.delenv('CODEX_THREAD_ID', raising=False)
    monkeypatch.delenv('CLAUDECODE', raising=False)
    settings.config_set(env.home, key, '2')
    monkeypatch.setenv('CODEX_THREAD_ID', 'synthetic')
    with pytest.raises(settings.AgentSettingRefusal): settings.config_set(env.home, key, '20')
    import test_grants
    from types import SimpleNamespace
    monkeypatch.delenv("CODEX_THREAD_ID")
    test_grants._granted(SimpleNamespace(ledger=env.home), env.tmp)
    monkeypatch.setenv("CODEX_THREAD_ID", "synthetic")
    assert cli.main(["config", "set", key, "3", "--note", "test under standing grant"]) == 0
    assert settings.resolve_setting(env.home, entry)[0] == 3


def test_a_repair_and_a_deactivation_preserve_uncommitted_prose_and_damaged_staging(env, monkeypatch):
    row = active(env, monkeypatch)
    md = env.skill_md()
    marker_like = original.line() + 'Example outside the managed block.'
    md.write_text(marker_like + '\n' + md.read_text(encoding="utf-8") + '\nUser uncommitted prose.\n', encoding="utf-8", newline="\n")
    md.write_text(md.read_text(encoding="utf-8").replace(scripts.END, '').replace(row['usage'], 'Changed managed usage.'), encoding="utf-8", newline="\n")
    assert skill_writer.draft_view(skill_writer.deployed_files(env.home, sk1.NAME))
    assert skill_writer.deployed_authored_sha256(env.home, sk1.NAME)
    for state in ('active', 'drafted'):
        if state == 'active':
            scripts.audit(env.home)
        else:
            scripts.deactivate(env.home, row['id'], note='test')
        assert marker_like in md.read_text(encoding="utf-8") and 'User uncommitted prose.' in md.read_text(encoding="utf-8")
        assert 'Changed managed usage.' not in md.read_text(encoding="utf-8")
        committed = git(env.root, 'show', 'HEAD:' + str(md.relative_to(env.root))).stdout
        assert marker_like not in committed and 'User uncommitted prose.' not in committed
        assert (scripts.BEGIN in committed) == (scripts.BEGIN in md.read_text(encoding="utf-8")) == (state == 'active')
        assert scripts.get(env.home, row['id'])['state'] == state


@pytest.mark.parametrize('usage', ['Counts arguments\nwrapped over two lines.\n', '<!-- forbidden -->', None, 'unreadable', 'holding-fails'])
def test_usage_draft_fake_overseer_run_and_resume(env, monkeypatch, usage):
    real_setting = settings.resolve_setting
    monkeypatch.setattr(settings, 'resolve_setting', lambda home, entry: (True, 'test') if entry.name == 'overseer.enabled' else real_setting(home, entry))
    original.fake(monkeypatch)
    build._lesson(env, build.RID)
    build._lesson(env, build.RID2)
    def phase(stage):
        build._rewrite_b('Prose rewrite applied.')(stage)
        folder = stage / 'skills' / sk1.NAME / 'scripts'
        folder.mkdir()
        (folder / 'count').write_text(GOOD, encoding="utf-8", newline="\n")
        if usage is not None: (folder / 'count.usage.md').write_text(usage, encoding="utf-8", newline="\n")
        build._build_b([build.RID2], name='later-skill')(stage)
    build._phases(monkeypatch, phase)
    if usage == 'holding-fails':
        def failed_hold(*a, **kw): raise ValueError('holding refused')
        monkeypatch.setattr(scripts, 'draft', failed_hold)
    if usage == 'unreadable':
        real_read = Path.read_bytes
        def failed_usage(path):
            if path.name == 'count.usage.md': raise PermissionError('unreadable usage')
            return real_read(path)
        monkeypatch.setattr(Path, 'read_bytes', failed_usage)
    real_write = skill_writer.write
    deferred = []
    def pause_later(home, name, files, **kw):
        if name == 'later-skill' and not deferred:
            deferred.append(name)
            return build._git_refusal(name)
        return real_write(home, name, files, **kw)
    monkeypatch.setattr(skill_writer, 'write', pause_later)
    first = build._run(env)
    first_report = build._report(first)
    assert 'Prose rewrite applied.' in env.skill_md().read_text(encoding="utf-8")
    assert deferred and build.overseer_run._unfinished_manifest(env.home) is not None
    second = build._run(env)
    assert build.overseer_run._unfinished_manifest(env.home) is None
    assert build._status(env, build.RID2) == 'routed'
    if usage and '<!--' not in usage and usage not in {'unreadable', 'holding-fails'}:
        assert scripts.rows(env.home)[0]['usage'] == 'Counts arguments wrapped over two lines.'
    else:
        assert 'dropped' in build._section(first_report, 'Refused / could not do')
        assert 'dropped' in build._section(build._report(second), 'Refused / could not do')


def test_change_request_closes_for_any_applied_write_to_same_skill(env, monkeypatch):
    from self_learn import skill_requests
    request = skill_requests.file_request(env.home, 'change', sk1.NAME, lessons=[], note='missing step', by='agent')
    answer = {**request, 'answer': 'changed', 'reason': 'step added', 'case': 'dropped.yaml'}
    manifest = {'run_id': 'test-run', 'skills': {'requests': [answer]}, 'cases': {
        'one': {'case_name': 'other.yaml', 'skill': {'action': 'write', 'state': 'applied', 'name': sk1.NAME}},
        'two': {'case_name': 'dropped.yaml', 'skill': {'action': 'write', 'state': 'refused', 'name': sk1.NAME}}}}
    work.settle(env.home, manifest, complete=True)
    assert skill_requests.requests(env.home)[0]['state'] == 'closed'
    assert skill_requests.requests(env.home)[0]['answer'] == 'changed'


def test_native_sdk_transcript_marks_tool_use(env, monkeypatch):
    import asyncio
    from claude_agent_sdk import AssistantMessage, SystemMessage, TextBlock, ToolUseBlock, ClaudeAgentOptions
    from self_learn.invocation_sdk.events import EventLog
    from self_learn import script_proof
    verdict = json.dumps({"verdict": "approve", "reasons": ["claimed"], "changes": [], "version": "a" * 64})
    messages = [SystemMessage(subtype="init", data={"model": original.OBSERVED_FABLE, "session_id": "native"}),
        AssistantMessage(content=[TextBlock(text=verdict), ToolUseBlock(id="use", name="Bash", input={"command": "unused"})], model=original.OBSERVED_FABLE)]
    class Client:
        async def connect(self): pass
        async def query(self, prompt): pass
        async def receive_response(self):
            for message in messages: yield message
    monkeypatch.setattr(sdk.lifecycle, "child_pid_of", lambda _: None)
    spec = sdk.TextOnlySpec(surface="analyst", prompt="review", cwd=env.home, timeout=2,
        containment=original.Containment("", "", (), (), True, "default"), log=lambda _: None, model=original.OBSERVED_FABLE)
    events, observed = EventLog(), []
    asyncio.run(sdk._run_session(spec, Client(), ClaudeAgentOptions(), events, lambda _: None, None, [], observed))
    assert events.tool_events and observed[-1]["tool_use"] is True
    with pytest.raises(ValueError, match="tool"):
        script_proof.inspect(observed, session="native", version="a" * 64)


@pytest.mark.parametrize('field,value', [('run', 'different-run'), ('at', '1900-01-01'), ('cost_usd', 0), ('proof', {})])
def test_verdict_cannot_overwrite_session_metadata(env, monkeypatch, field, value):
    original.fake(monkeypatch)
    real = sdk.SdkBackend.text_session
    def injected(self, spec):
        outcome = real(self, spec)
        result = json.loads(outcome.stdout)
        result[field] = value
        text = json.dumps(result)
        messages = [dict(m) for m in outcome.review_messages]
        messages[-1]['text'] = text
        return replace(outcome, stdout=text, review_messages=tuple(messages))
    monkeypatch.setattr(sdk.SdkBackend, 'text_session', injected)
    row = scripts.review(env.home, original.held(env)['id'], note='test')
    assert row['state'] == 'drafted' and row['review']['verdict'] == 'no review'
    assert row['review']['run'] is None and row['review']['cost_usd'] == 0.12
    assert not row['review']['at'].startswith('1900')


