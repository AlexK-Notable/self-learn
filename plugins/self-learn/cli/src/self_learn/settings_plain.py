"""Plain words for the settings registry (w33-humane lane 0, S-135).

The settings page groups settings by what a person is trying to do, and
says what each one does in plain words. Those words live here, beside the
registry (:mod:`self_learn.settings`), so the page never keeps its own copy
that drifts the first time a setting is added: an import-time check below
refuses a registry entry with no plain words, and plain words for a name
the registry does not have.

``config get --json`` carries four fields per row from this table:

- ``group``: the id of one of :data:`GROUPS`, in the page's order;
- ``label``: a short plain name ("Read my sessions overnight");
- ``plain``: a few plain sentences saying what the setting does for the person;
- ``cost``: ``"yes"`` when it is about real money, ``"may"`` when that depends on
  another setting (the sentences say which), ``""`` when their Claude plan always pays.

The registry's own ``description`` stays the technical note.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["GROUPS", "GROUP_IDS", "Plain", "plain_for"]


@dataclass(frozen=True)
class Group:
    #: stable id, carried as each row's ``group``
    id: str
    #: the page's heading
    title: str
    #: one plain sentence under the heading ("" for none)
    intro: str
    #: True: the page shows the group closed until opened
    folded: bool


#: The settings page's groups, in page order.
GROUPS: tuple[Group, ...] = (
    Group("runs", "What runs on its own",
          "The jobs that run without you. Turning one off stops it until you turn it on again.", False),
    Group("nightly", "How much self-learn reads for lessons",
          "Each night self-learn reads the sessions you finished and writes down the lessons in them, as much as these "
          "numbers allow.", False),
    Group("occasions", "Finding when lessons applied",
          "Self-learn reads what your agents did, to learn which of your lessons get used and which get ignored.", False),
    Group("you", "What self-learn knows about you",
          "Self-learn reads your conversations, works out how you decide, and writes that on the You page.", False),
    Group("findings", "The findings on the You page",
          "At the top of the You page self-learn writes what stands out in how you decide, and checks every sentence "
          "before you see it.", False),
    Group("deciding", "Deciding and drafting lessons",
          "Self-learn drafts suggestions for new lessons, decides them each night, and goes over its decisions once a "
          "week.", False),
    Group("asked", "Answers and chats you start",
          "Self-learn does this work only when you ask it something.", False),
    Group("accounts", "Who pays for model calls",
          "Claude answers short jobs by default. After a trial and your approval for the job, self-learn can use "
          "an OpenAI API key, a Gemini API key, OpenRouter, Codex on your ChatGPT login or agy on your Google login. "
          "With the OpenAI API key, OpenAI normally keeps abuse logs for up to 30 days and does not train its "
          "foundation models on your text by default. With the Gemini API key, Google keeps abuse logs for 55 days. "
          "Google excludes paid API prompts and answers from product improvement. Unpaid use may allow training "
          "and human review. Check the separate data controls below before using either personal login.", False),
    Group("share", "Sharing nightly work between accounts",
          "Each night self-learn writes down how it would have shared its short jobs between your subscriptions and "
          "credits, so that you can look at the record before anything changes. It only writes this down. “Order of "
          "accounts” still decides who does the work, and nothing here spends money. What one request takes from a "
          "subscription is an estimate. A number you change here counts from the next night.", False),
    Group("models", "Which model does what",
          "A model name such as sonnet or opus, or a full model id.", False),
    Group("attention", "How it gets your attention", "", False),
    Group("reading", "What the overnight read looks at",
          "Where it finds your sessions, and which ones it skips.", True),
    Group("time", "Time limits and pacing",
          "How long each kind of job may run before it is stopped, and how often jobs start.", True),
    Group("turns", "What one model call may use",
          "A model works in steps, such as reading one file, and self-learn stops a call that goes past these numbers.", True),
    Group("bedrock", "Amazon Bedrock",
          "Only used when the model provider is set to bedrock.", True),
    Group("advanced", "Everything else", "", True),
)
GROUP_IDS: frozenset[str] = frozenset(g.id for g in GROUPS)


@dataclass(frozen=True)
class Plain:
    group: str
    label: str
    plain: str
    #: real money: "yes", "may" (it depends on another setting) or ""
    cost: str = ""


def _p(group: str, label: str, plain: str, cost: str = "") -> Plain:
    return Plain(group, label, plain, cost)


_JOB = {
    "worker": "drafting suggestions for new lessons",
    "miner": "the overnight read of your sessions",
    "analyst": "the one-off suggestion for a single lesson",
    "steward": "the nightly review",
    "overseer": "the weekly check",
    "ask": "the inbox's “Ask about this” agent",
}

_TABLE: dict[str, Plain] = {
    "models.script_review": _p("models", "Script reviewer", "Only a Fable model may approve a local skill helper."),
    # ---------------------------------------------------------------- runs
    "miner.enabled": _p("runs", "Read my sessions overnight",
        "Each night, read the day's Claude Code sessions and write down new lessons. Off stops every overnight read."),
    "overseer.enabled": _p("runs", "Weekly check",
        "Once a week, re-check the nightly review's decisions and write the weekly report."),
    "steward.enabled": _p("runs", "Nightly review",
        "Each night after the read, decide the new lessons and carry the decisions out. A safety switch."),
    "overseer.skill_writing": _p("runs", "Install the skills it writes",
        "On: the weekly check installs the skills it writes. Off: it only drafts them for you to look at."),
    "overseer.skill_discovery": _p("runs", "Look for new skills",
        "Let the weekly check look for groups of lessons that would make a skill, and decide each idea (one more model call a week)."),
    "overseer.hook_activation": _p("runs", "Turn on warnings it writes",
        "Let the weekly check switch on the warning hooks it writes, after testing them. Off: it places them but leaves them off."),
    "hosts.extra_roots": _p("runs", "Folders outside home it may register",
        "Folders on another disk. The weekly check may register a project inside one of them as a place lessons are written. The folder itself never counts; only what is inside it."),
    "premises.enabled": _p("runs", "Re-check what rules assume",
        "Each day, check whether the facts a rule depends on (a file, a version, a setting) are still true."),
    "always_loaded.user_word_budget": _p("runs", "Room for lessons every session loads",
        "The most words of lessons your main instructions file may hold. Over it, the nightly review moves the least-used lessons somewhere cheaper. 0 turns the limit off."),
    "worker.enabled": _p("runs", "Bring back retired drafting",
        "The nightly review decides lessons directly. Turn this on to let the worker draft suggestions again, including runs started by hand."),
    "worker.autokick": _p("runs", "Drafting starts itself",
        "When drafting is enabled, let it start a follow-on run by itself when more lessons arrive. A safety switch."),
    "miner.autokick": _p("runs", "Overnight read starts itself",
        "Let the overnight read be started by its watchdog when a run was missed. A safety switch."),
    "miner.tasks_enabled": _p("runs", "Keep track of unfinished work",
        "While reading sessions overnight, also note work a session said it would do or found and left undone. Two days later it checks later sessions and your znote tracker, and files what is still undone there as an idea."),
    "miner.engine": _p("runs", "How sessions are read",
        "Self-learn reads long sessions in parts and asks again about work it missed. The older all-sessions-in-one-digest way was retired on 2026-11-12; an old setting naming it reads as this."),
    "serve.restart_on_new_code": _p("runs", "Restart on new code",
        "Restart the background service between jobs when the self-learn code on disk has changed."),
    "serve.reads": _p("advanced", "Background service answers the pages",
        "On, the background service hands these pages what they show, which is quick because it is already "
        "running. Off, each page starts a self-learn command for everything it shows, which is slower. Takes "
        "effect when the background service next starts."),
    # ------------------------------------------------------------- nightly
    "miner.max_sessions_per_run": _p("nightly", "Sessions read in one night",
        "Each night self-learn reads the Claude Code sessions you finished and writes down the lessons in them. "
        "Each part of a long session and each second look counts toward this total. With a "
        "higher number self-learn catches up sooner after a busy day."),
    "miner.max_run_usd": _p("nightly", "Most one night's reading may use",
        "Self-learn opens no more sessions once the night's reading for lessons has used this much, counted at API "
        "prices, and reads the remaining ones the next night. The top of the settings page says who pays.",
        cost="may"),
    "miner.parallel": _p("nightly", "Sessions read at once",
        "Self-learn reads this many of last night's sessions at the same time, eight at most. With a lower number the "
        "reading for lessons takes longer and leaves nothing out."),
    "miner.cap_max": _p("nightly", "Most lessons written down in one night",
        "Self-learn writes down at most this many lessons from your sessions in one night. Self-learn keeps any "
        "further lessons and writes them down on the following nights."),
    "miner.cap_per_session": _p("nightly", "Lessons allowed for each session read",
        "After a night with few sessions self-learn writes down fewer lessons: this many times the number of sessions "
        "read, and never more than the night's own limit. One session may still give more lessons than this number. "
        "Self-learn keeps the other lessons and writes them down on the following nights."),
    "miner.pending_gate": _p("nightly", "Pause reading when this many lessons wait",
        "When this many lessons are waiting for a decision, self-learn reads no sessions that night, so that the pile "
        "stops growing. Self-learn reads the missed sessions on the first night after enough lessons have been "
        "decided."),
    "miner.failed_runs_per_night": _p("nightly", "Failed readings before a night is given up",
        "When self-learn reads last night's sessions and every answer fails, it starts the reading again two hours "
        "later. After this many failed readings self-learn waits for the next night, which reads the same sessions, "
        "so no lesson is lost. With a higher number a night with a short outage is more often saved."),
    "miner.tasks_per_night": _p("nightly", "Most unfinished work filed in one night",
        "When a session ended with work left undone, self-learn files that work as an idea in your znote tracker, so "
        "that you can find it again. Self-learn files at most this many ideas in one night and files the rest on the "
        "following nights; 0 files none."),
    "miner.tasks_checked_per_night": _p("nightly", "Unfinished work checked in one night",
        "Before self-learn files unfinished work, it looks in your later sessions and in your tracker to see whether "
        "the work was done after all. Self-learn checks at most this many pieces of work in one night and leaves the "
        "rest for the following nights. Self-learn drops a piece of work that has waited 30 days, so a higher number "
        "means that less is dropped unchecked."),
    "miner.tasks_tries": _p("nightly", "Tries to settle one piece of unfinished work",
        "Sometimes self-learn gets no clear answer on whether unfinished work was done later. After this many such "
        "checks self-learn drops that piece of work, and you find nothing about it in your tracker, so with more "
        "tries fewer are lost this way. When self-learn answers that the work should be filed but did not search "
        "first, that check is not counted, and self-learn checks the work again another night."),
    "miner.read_tokens": _p("nightly", "Session size before reading in parts",
        "Self-learn counts the outline and the work it needs to open, in tokens (words or pieces of words). "
        "Above this estimate it tries to read in parts so a summary is less likely to replace the details. "
        "If the outline alone reaches this size, it keeps the read together because every part needs the outline. "
        "Smaller parts can mean more calls and leave more sessions for another night."),
    "miner.spine_tokens": _p("nightly", "Session size before shortening",
        "When a session is longer than this many tokens (a token is a word or a piece of one), self-learn shortens "
        "what the agent wrote before reading the session for lessons. Self-learn never shortens your own words and "
        "can look up what was cut. With a higher number self-learn sees more of a long session at once and uses more "
        "tokens for it."),
    # ----------------------------------------------------------- occasions
    "accounts.order": _p("accounts", "Order of accounts",
        "Self-learn asks these accounts in order to write titles, read conversations at night and do other "
        "short jobs. Self-learn skips accounts you leave out and tries the next when one fails or reaches its "
        "limit. With only “plan”, Claude answers these jobs on your plan. API providers can charge for calls "
        "on a key. Anthropic can charge for usage credits after your plan runs out if you enabled them. "
        "Self-learn cannot limit those credits.", cost="yes"),
    "accounts.opened": _p("accounts", "Jobs tried on other models",
        "You choose which short jobs other accounts may answer after you compare trial answers with "
        "Claude’s. A trial sends up to 30 recorded exchanges containing your conversations to the company you "
        "name and uses subscription allowance or costs money on an API key. You record your judgement when you approve the model for the job. "
        "If you leave this empty, Claude answers all short jobs.", cost="yes"),
    "accounts.gemini_paid_project": _p("accounts", "The Gemini key belongs to a paid project",
        "Self-learn can use the Gemini API key for answers only after you confirm in Google AI Studio that billing is on "
        "for the API key’s project. Finding lessons by meaning is separate. Switch this off before changing the key "
        "and on again only after checking its new project.", cost="yes"),
    "accounts.other_sign_in": _p("accounts", "Overnight jobs without a Claude plan",
        "Self-learn uses your Claude plan login for the nightly search of your sessions for lessons, the "
        "nightly decisions about lessons and the weekly review. These three jobs wait if another account would "
        "pay. Short jobs follow the order above. If you have no plan, you can switch this on to let an API "
        "key, Console account or cloud pay for the three jobs. Self-learn sets no limit on those charges.", cost="yes"),
    "accounts.openai_monthly_usd": _p("accounts", "Monthly limit for the OpenAI key",
        "The most self-learn may charge to your OpenAI key in one calendar month (UTC), by its own estimate. "
        "At the limit its work goes to the next account. With 0 it never uses the key. A limit set at OpenAI "
        "itself is the safest stop.", cost="yes"),
    "accounts.gemini_monthly_usd": _p("accounts", "Monthly limit for the Gemini key",
        "The most self-learn may charge to your Gemini key for answers in one calendar month (UTC), by its own "
        "estimate. At the limit its work goes to the next account. With 0 it never uses the key for answers. "
        "A limit set at Google itself is the safest stop. The weekly search’s embeddings have a limit of their own.",
        cost="yes"),
    "accounts.openrouter_monthly_usd": _p("accounts", "Monthly limit for OpenRouter",
        "Self-learn can spend up to this many US dollars each calendar month (UTC) on your OpenRouter API key. "
        "Zero keeps it off. Failed calls still count at their highest expected cost. Set a cap on the key too.",
        cost="yes"),
    "accounts.openrouter_destination": _p("accounts", "Model and company at OpenRouter",
        "Self-learn sends private text through OpenRouter to one company. Use meta/muse-ember-1.1~google-vertex/global "
        "for Google. Leave empty to keep this route closed. Each job needs a trial for this pair."),
    "accounts.openrouter_account_checked": _p("accounts", "When you checked OpenRouter",
        "Before sharing conversations, check the workspace and key. Turn off default and locked plugins, Broadcast "
        "exports for this key, input and output logging, classifiers, use of inputs and outputs in both privacy "
        "settings, redacting guardrails, your own Google key and shadow copies. Screening and sampling still occur. "
        "Enter the date you confirmed all eight checks (YYYY-MM-DD, UTC). Clear it before changing accounts or keys."),
    "accounts.codex_program": _p("accounts", "Codex program",
        "On a personal ChatGPT plan, OpenAI may use Codex conversations to improve its models. Before opening "
        "this route, check that “Improve the model for everyone” is off in ChatGPT Settings under Data controls. "
        "Give the full path to the Codex binary. Avoid wrapper scripts. Run accounts prove codex after setup and updates."),
    "accounts.codex_home": _p("accounts", "Private folder for Codex",
        "Give the full path to a separate folder only you can open. Sign in there once for self-learn. "
        "Never copy or link your everyday sign-in."),
    "accounts.agy_program": _p("accounts", "Antigravity program",
        "On a personal plan, Google may use interactions to improve its models and people may review them. "
        "Before opening this route, check that Telemetry is off in Antigravity settings. Leave the path empty "
        "until you review Google’s terms. Use the full path to the agy binary. Avoid wrapper scripts. "
        "Run accounts prove agy after setup and updates."),
    "accounts.agy_home": _p("accounts", "Private folder for agy",
        "Give the full path to a separate folder only you can open, with its own Google sign-in and the "
        "one-answer agent. Check that it uses the intended plan before sharing private conversations."),
    "accounts.share_mode": _p("share", "Keep a record of the share-out",
        "With “observe”, self-learn writes down which account each piece of the night's work would have gone to, and "
        "with “off” it writes nothing down."),
    "accounts.share_plan_points": _p("share", "Claude plan: most for one night",
        "One night may use at most this many points, out of 100, of the weekly allowance of your Claude plan."),
    "accounts.share_plan_floor": _p("share", "Claude plan: keep for you",
        "The night gives your Claude plan no more work once only this many points, out of 100, of its week are left."),
    "accounts.share_codex_points": _p("share", "ChatGPT plan: most for one night",
        "One night may use at most this many points, out of 100, of the weekly allowance of your ChatGPT plan."),
    "accounts.share_codex_floor": _p("share", "ChatGPT plan: keep for you",
        "The night gives your ChatGPT plan no more work once only this many points, out of 100, of its week are left."),
    "accounts.share_agy_points": _p("share", "Google plan: most for one night",
        "One night may use at most this many points, out of 100, of the weekly allowance of your Google plan."),
    "accounts.share_agy_floor": _p("share", "Google plan: keep for you",
        "The night gives your Google plan no more work once only this many points, out of 100, of its week are left."),
    "accounts.share_fable_points": _p("share", "Claude Fable: most for one night",
        "One night's work for a Fable model may use at most this many points, out of 100, of Fable's own weekly "
        "allowance, and has to fit the night's part of your Claude plan as well."),
    "accounts.share_fable_floor": _p("share", "Claude Fable: keep for you",
        "The night gives Fable models no more work once only this many points, out of 100, of Fable's own week are left."),
    "accounts.share_anthropic_pace": _p("share", "Anthropic credit: how it is spread",
        "With “even”, a night may use what is left of the monthly limit for the Anthropic key divided by the nights until "
        "the credit renews; with “fixed”, it may use the amount you set for a night."),
    "accounts.share_anthropic_renewal_day": _p("share", "Anthropic credit: day it renews",
        "The day of the month your Anthropic credit renews, so that what is left lasts until then (a day the "
        "month does not have means its last day); with 0, and until self-learn has recorded a full period, it lasts to "
        "the calendar month's last day (UTC)."),
    "accounts.share_anthropic_nightly_usd": _p("share", "Anthropic credit: amount for a night",
        "With “fixed”, one night may use at most this many US dollars of your Anthropic credit, and 0 gives that credit "
        "no work. Today the figure only shapes the record of the share-out; once the share-out directs real work, "
        "what a night uses here is money on that API key.", cost="may"),
    "accounts.share_openai_pace": _p("share", "OpenAI credit: how it is spread",
        "With “even”, a night may use what is left of the monthly limit for the OpenAI key divided by the nights until "
        "the credit renews; with “fixed”, it may use the amount you set for a night."),
    "accounts.share_openai_renewal_day": _p("share", "OpenAI credit: day it renews",
        "The day of the month your OpenAI credit renews, so that what is left lasts until then (a day the "
        "month does not have means its last day); with 0, and until self-learn has recorded a full period, it lasts to "
        "the calendar month's last day (UTC)."),
    "accounts.share_openai_nightly_usd": _p("share", "OpenAI credit: amount for a night",
        "With “fixed”, one night may use at most this many US dollars of your OpenAI credit, and 0 gives that credit "
        "no work. Today the figure only shapes the record of the share-out; once the share-out directs real work, "
        "what a night uses here is money on that API key.", cost="may"),
    "accounts.share_gemini_pace": _p("share", "Gemini credit: how it is spread",
        "With “even”, a night may use what is left of the monthly limit for the Gemini key divided by the nights until "
        "the credit renews; with “fixed”, it may use the amount you set for a night."),
    "accounts.share_gemini_renewal_day": _p("share", "Gemini credit: day it renews",
        "The day of the month your Gemini credit renews, so that what is left lasts until then (a day the "
        "month does not have means its last day); with 0, and until self-learn has recorded a full period, it lasts to "
        "the calendar month's last day (UTC)."),
    "accounts.share_gemini_nightly_usd": _p("share", "Gemini credit: amount for a night",
        "With “fixed”, one night may use at most this many US dollars of your Gemini credit, and 0 gives that credit "
        "no work. Today the figure only shapes the record of the share-out; once the share-out directs real work, "
        "what a night uses here is money on that API key.", cost="may"),
    "accounts.share_openrouter_nightly_usd": _p("share", "OpenRouter: amount for a night",
        "One night may use at most this many US dollars of your OpenRouter balance, and 0 gives OpenRouter no work. "
        "Today the figure only shapes the record of the share-out; once the share-out directs real work, what a night uses "
        "here is money from that balance.", cost="may"),
    "accounts.share_block_requests": _p("share", "Requests that stay together",
        "This many requests of the same kind are given to an account as one portion, so a higher number means fewer, "
        "larger portions and a less even night; a request that no longer fits its portion's account goes to none."),
    "accounts.share_refresh_secs": _p("share", "Seconds between looks at what is left",
        "While the night's work runs, self-learn checks again how much of each allowance is left once its last look is "
        "older than this, and uses the new figure from the next portion of work on; a figure older than an hour never "
        "counts."),
    "accounts.share_reader": _p("share", "Program that reports what is left",
        "The full path of a program you trust that reports what is left of your subscriptions and your OpenRouter "
        "balance, which self-learn runs by itself during the night with “--fresh” and expects to print JSON; without "
        "it the night can only be shared between the credits self-learn counts itself."),
    "occasions.route": _p("accounts", "Where the search for lesson use runs",
        "Self-learn reads work and checks where lessons applied. With “auto” it asks the accounts in order. "
        "With “subscription” it stays on your Claude plan. The old value “api” means “auto”. An API key can be charged in auto mode.", cost="yes"),
    "occasions.api_monthly_usd": _p("accounts", "Monthly limit for the Anthropic key",
        "This limits what self-learn may charge to your Anthropic key for all short jobs in one calendar month "
        "(UTC), by its own estimate. At the limit it goes to the next account. With 0 it never uses this key. "
        "A limit at Anthropic itself is the safest stop.", cost="yes"),
    "occasions.embed_monthly_usd": _p("occasions", "Monthly search embedding limit",
        "The most the weekly search may spend in one calendar month (UTC) on embeddings, which let self-learn find "
        "work that means the same as a lesson in other words. Google charges your Gemini key for them. At the limit "
        "self-learn searches with the lesson's own words alone and may miss some places until the next month; 0 turns "
        "embeddings off.",
        cost="yes"),
    "occasions.calls_per_night": _p("occasions", "Groups of work read in one night",
        "Each night self-learn reads what your agents did and notes where one of your lessons applied and how that "
        "went. At 40 pieces per call, 45 calls read up to 1,800 pieces a night and 12 calls read up to 480. "
        "When more is waiting than these calls can read, work from sessions you typed in goes first, then the work that "
        "sounds most like one of your lessons, and the rest waits for the next night. By default self-learn gives up on "
        "work it hasn't read within 7 days. "
        "A busy day may need a higher limit. "
        "Self-learn can make as many calls again to check findings. These calls are paid for by the accounts in order. Calls on an API key can cost money.",
        cost="may"),
    "occasions.pieces_per_call": _p("occasions", "Pieces of work in one group",
        "When self-learn looks for places where a lesson applied, it reads this many pieces of your agents' work "
        "together. With a higher number self-learn gets through more work each night, and has more to keep in view at "
        "once. These calls are paid for by the accounts in order. Calls on an API key can cost money.",
        cost="may"),
    "occasions.shortlist_command": _p("occasions", "Program to rank lessons overnight",
        "With this blank the reader considers every lesson. Otherwise self-learn runs this command once before "
        "reading and gives it pieces of your private sessions and questions about your lessons. Use only a program "
        "you trust. Write the path in full. No shell runs, so ~, variables and pipes do not work. The program "
        "can take time and may cost money. Work it misses gets the full list.", cost="may"),
    "occasions.shortlist_keep": _p("occasions", "Ranked lessons to consider per piece",
        "The nightly reader focuses on this many of the most likely lessons, plus any without a question yet. "
        "A smaller list gives it less to weigh but may rule out the right lesson. A larger list adds more words "
        "to each request, which can cost money on an API key.", cost="may"),
    "occasions.shortlist_secs": _p("occasions", "Seconds to wait for lesson rankings",
        "A longer wait lets the program rank lessons for more pieces, delaying the reading and the jobs after it. "
        "A shorter wait frees the machine sooner. At the limit self-learn stops the program and reads everything "
        "it missed with the full lesson list."),
    "occasions.shortlist_hold_back": _p("occasions", "Pieces in 100 kept for comparison",
        "The reader considers every lesson for a random share of the work so you can see whether shorter lists help. "
        "The program ranks all eligible pieces. A larger share leaves more of those rankings unused by the reader "
        "for comparison. A smaller share gives more pieces a short list. Zero turns off the comparison. "
        "At 100 no lesson is hidden from the reader, and those nights are reported apart from the comparison."),
    "occasions.wait_days": _p("occasions", "Days a piece of work waits to be read",
        "Work that self-learn could not read on the night after it was done waits for a later night. Self-learn never "
        "reads work that has waited longer than this many days, so what that work shows about your lessons is lost. A "
        "higher number, up to 30, gives quiet nights more time to catch up. These calls are paid for by the accounts in order. Calls on an API key can cost money.",
        cost="may"),
    "occasions.checks_per_call": _p("occasions", "Reported problems checked together",
        "When self-learn notes that an agent ignored a lesson or ran into the trouble the lesson warns of, it looks a "
        "second time before changing the lesson. Self-learn checks at most this many such notes in one call and puts "
        "the rest into the next call; a higher number takes fewer calls and gives each note less attention. These "
        "calls are paid for by the accounts in order. Calls on an API key can cost money.",
        cost="may"),
    "occasions.search_calls": _p("occasions", "Groups checked in the weekly search",
        "Once a week self-learn searches the last month of work for lessons that nobody has seen apply, so that a "
        "useful lesson is not taken for a useless one. Self-learn checks at most this many groups of possible places, "
        "and lessons left out come first the next week. This number limits calls for judging (each retry "
        "or move to another account counts as one), and wording the searches may take as many calls again."),
    "occasions.question_calls": _p("occasions", "Calls to write lesson questions each night",
        "When the nightly reader uses a short list, self-learn writes a question for each new or reworded lesson "
        "to help choose which lessons fit each piece of work. Until the question is ready, the reader still considers "
        "that lesson. After three unusable replies it waits for the lesson to change. Ranking starts when 90% of "
        "the other lessons have questions. Each call covers up to 24 lessons. A higher limit catches up sooner. "
        "A lower one spreads the work over more nights. Retries count too. Calls on an API key can cost money.",
        cost="may"),
    "occasions.parallel": _p("occasions", "Groups of work read at once",
        "Self-learn reads and searches this many groups of your agents' work at the same time, eight at most, when "
        "looking for places where a lesson applied. With a lower number this takes longer and leaves nothing out. "
        "These calls are paid for by the accounts in order. Calls on an API key can cost money.",
        cost="may"),
    # ----------------------------------------------------------------- you
    "user_model.stretches_per_night": _p("you", "Stretches of conversation read in one night",
        "Each night self-learn reads your new conversations for moments that show how you decide, and keeps the You "
        "page current from those moments. Self-learn reads at most this many stretches of about 80,000 characters in "
        "one night and goes on with the rest the next night; 0 reads none."),
    "user_model.predictions_per_night": _p("you", "Decisions of yours predicted in one night",
        "Self-learn tests what the You page says about you by predicting decisions you have already made, before "
        "learning from them. Self-learn predicts at most this many of your newest decisions in one night, with up to "
        "two calls for each and one more that compares them all. A higher number tests the page harder, because "
        "self-learn almost never comes back to the decisions left out; 0 predicts none."),
    "user_model.miss_calls_per_night": _p("you", "Calls that learn from wrong predictions",
        "When self-learn predicted you wrongly, or a decision made for you was reversed, self-learn works out which "
        "conclusion about you has to change. Self-learn makes at most this many calls for that in one night and "
        "leaves the other cases for the next night. These calls count towards “Calls that keep conclusions about you "
        "right”."),
    "user_model.miss_tries": _p("you", "Tries on one wrong prediction",
        "Sometimes self-learn gets no usable answer about why a prediction of your decision was wrong. After this "
        "many tries self-learn leaves that prediction for six days and then tries again, so nothing is dropped. With "
        "more tries self-learn learns from it sooner, and other wrong predictions wait longer."),
    "user_model.upkeep_calls_per_night": _p("you", "Calls that keep conclusions about you right",
        "Each night self-learn checks that the moments behind a conclusion about you really support it, and rewrites "
        "sentences that talk about you instead of to you. Self-learn makes at most this many calls for that in one "
        "night, the ones for wrong predictions included, and goes on with the rest the next night."),
    "user_model.cases_per_night": _p("you", "Settled conclusions reopened in one night",
        "When what you said later speaks strongly against something you settled on the You page, self-learn makes the "
        "case for a change and has a separate call judge it. Self-learn has at most this many cases judged in one "
        "night and leaves the rest for a later night; 0 leaves what you settled alone. You see every change made this "
        "way and can put your version back."),
    "user_model.rethink_after_moments": _p("you", "New moments before self-learn rethinks",
        "Self-learn rethinks everything on the You page once your conversations have given this many new moments. "
        "With fewer, self-learn waits for more moments, for an answer of yours, or for the number of days set below. "
        "A lower number keeps the page more current and uses more of your Claude plan."),
    "user_model.rethink_after_days": _p("you", "Days before self-learn rethinks anyway",
        "When your conversations gave only a few new moments, self-learn still rethinks the You page once this many "
        "days have passed since the last time. Without any new moment self-learn waits. A lower number keeps the page "
        "more current in quiet weeks."),
    "user_model.rethink_tries": _p("you", "Tries to rethink the You page",
        "Self-learn checks every new version of the You page before you see it, and sends a version with mistakes "
        "back to be corrected. After this many versions with mistakes the You page stays as it was, and self-learn "
        "tries again the next night. With more tries a night ends without a new page less often, and every try is a "
        "long call."),
    "user_model.sorted_per_night": _p("you", "Conclusions sorted in one night",
        "On the You page self-learn sorts the conclusions about you under perspectives. Self-learn looks for the "
        "right perspective for at most this many conclusions in one night. The others show as waiting and have their "
        "turn on the following nights."),
    "user_model.sorting_calls_per_night": _p("you", "Calls that sort conclusions",
        "Self-learn sorts the night's conclusions under perspectives with one call, and makes further calls only for "
        "conclusions whose answer could not be used. At this many calls self-learn stops and leaves those conclusions "
        "for the next night, so a higher number only helps after unusable answers; 0 sorts none."),
    "user_model.tries": _p("you", "Tries before something about you is left alone",
        "Sometimes self-learn gets no usable answer about a stretch of your conversations, a decision to predict, a "
        "sentence to rewrite or a conclusion to sort. After this many failed tries self-learn gives up on that one "
        "thing. Self-learn then never reads that stretch or predicts that decision, and tries a sentence or a "
        "conclusion again once its words change, so more tries lose less."),
    # ------------------------------------------------------------ findings
    "user_model.findings_calls_per_night": _p("findings", "Calls for findings in one night",
        "Self-learn writes the findings at the top of the You page, checks every sentence against what you said and "
        "did, and corrects the sentences that fail. Self-learn makes at most this many calls for that in one night. "
        "How many a night needs varies, but self-learn starts writing only with three calls free, and goes on with a "
        "waiting finding only with two. With more calls self-learn can correct a finding more times before giving up "
        "on it, so fewer are dropped. At the limit, a finding on the page that was not checked yet stays, and one that "
        "failed its check and was not corrected leaves the page."),
    "user_model.findings_calls_by_hand": _p("findings", "Calls for findings you ask for",
        "When you start the findings yourself from a terminal, trial runs included, self-learn makes at most this "
        "many calls in 20 hours to write, check and correct them. How many a run needs varies, but self-learn starts "
        "writing only with three calls free, and goes on with a waiting finding only with two. At the limit "
        "self-learn stops and tells you. A finding on the You page that was not checked yet stays, and one that failed "
        "its check and was not corrected leaves the page. With more calls you can start "
        "them more often, and fewer new findings are dropped."),
    "user_model.findings_runs_per_week": _p("findings", "Times new findings are written in a week",
        "Self-learn writes new findings for the You page at most this many times in seven days, on a night or when "
        "you ask. On the other nights self-learn only checks and corrects the findings already on the page, when "
        "something behind one has changed. When no finding is left on the page and these runs are used up, one night in seven days "
        "may write once more, so that the page does not stay empty for days: that is at most one more writing run a week, "
        "and none while a finding stands. A higher number brings you new findings more often; with 0 self-learn begins no new ones, "
        "and still finishes one that it had begun before."),
    "user_model.findings_tries": _p("findings", "Later nights for an unfinished finding",
        "When self-learn gets no usable answer about a new finding, the finding waits, and self-learn tries again on "
        "at most this many later nights. After that self-learn drops the finding, and you never see it. Self-learn "
        "writes no other findings while one waits, so a higher number saves more of them and can hold up new ones "
        "longer. A finding on the page stays for as many nights when a fact in it has changed and self-learn gets no "
        "usable answer about it, and then leaves the page."),
    # ------------------------------------------------------------ deciding
    "worker.batch_cap": _p("deciding", "Lessons drafted per call",
        "When drafting is enabled, self-learn suggests a kind and a destination for each new lesson. "
        "Self-learn drafts this many lessons in one call and makes another call for the rest, so nothing is left out."),
    "worker.tries_per_lesson": _p("deciding", "Tries to draft one lesson",
        "When drafting is enabled, self-learn tries again if a suggestion cannot be used. After this many unusable "
        "suggestions in a row self-learn leaves the lesson for a day, or until it changes. The nightly review can "
        "still decide the lesson without a suggestion, so more tries only make it more likely that one is there."),
    "steward.packet_size": _p("deciding", "Lessons per nightly review call",
        "Each night self-learn decides what becomes of the new lessons: where each one goes, or that it is not worth "
        "keeping. Self-learn decides this many lessons in one call, ten at most, and makes as many calls as the night "
        "needs, so nothing is left out."),
    "runs.attempt_cap": _p("deciding", "Tries before giving up",
        "When a call of the nightly review or of the weekly check fails, self-learn tries again. After this many "
        "failed tries self-learn hands the lessons of a nightly review to the weekly check, and puts off a weekly "
        "check until the next week."),
    "steward.cooldown_secs": _p("deciding", "Gap between nightly reviews",
        "Self-learn waits at least this long after one review of your new lessons before starting another, so that a "
        "review you started in the afternoon does not stop the night's. Self-learn tries a review that failed again "
        "after two hours."),
    "premises.changed_per_night": _p("deciding", "Rules looked at after a change",
        "Many of your rules depend on a fact, such as a file or a program's version. When such a fact changes, "
        "self-learn decides in the nightly review whether the rule still holds, for at most this many rules in one "
        "night; the rules in one file that somebody edited count as one. Self-learn takes the rules that have waited "
        "longest first and leaves the rest for the next night, so with a higher number a wrong rule stays in use for "
        "less time; 0 decides none."),
    "premises.backfill_per_night": _p("deciding", "Older rules given checks each night",
        "Self-learn can only notice that a rule is out of date once the facts behind it are written down. Self-learn "
        "writes down those facts for at most this many older rules in one night, during the nightly review, and goes "
        "on the next night; 0 pauses this."),
    "premises.rotation_days": _p("deciding", "Re-read each rule every",
        "Self-learn reads every rule in use again after this many days and decides whether it still holds. With 0 "
        "self-learn stops doing so, and a rule that went out of date unnoticed stays in use."),
    "premises.rotation_per_night": _p("deciding", "Rules re-read each night",
        "When rules are due to be read again, self-learn reads at most this many in one nightly review and leaves the "
        "rest for the next. With “auto” self-learn picks the number that gets through all your rules once in the "
        "period above."),
    "overseer.max_model_calls": _p("deciding", "Model calls in one weekly check",
        "Once a week self-learn goes over the decisions of the nightly reviews, looks for skills worth writing and "
        "writes the weekly report. Self-learn needs three calls for that, or two when “Look for new skills” is off. A "
        "higher number changes nothing, and with a lower one self-learn does no weekly check at all."),
    "overseer.script_reviews_per_run": _p("deciding", "Script reviews per weekly check",
        "When self-learn writes a small helper script for one of your skills, a second model reads the script before "
        "any agent may run it. Self-learn has at most this many scripts read in one weekly check and leaves the "
        "others as drafts until a later one, so with a higher number a new script is ready sooner."),
    "scripts.reviews_per_day": _p("deciding", "Script reviews you ask for per day",
        "When you ask for a review of a helper script, a second model reads the script before any agent may run it. "
        "Self-learn allows at most this many of these reviews in one day (UTC) and refuses more until the next day; 0 "
        "allows none."),
    "titles.tries": _p("deciding", "Tries to write one title",
        "Self-learn writes a short title for every lesson and a headline for every weekly report, so that you can "
        "tell them apart in a list. After this many failed tries, of up to two calls each, self-learn leaves the "
        "lesson or report without one until its text changes. With more tries fewer are left without one."),
    # ---------------------------------------------------------------- runs
    "worker.repair": _p("runs", "Retry a failed draft",
        "When drafting is enabled, turn this on to allow one more call to correct mistakes in suggestions. "
        "Off, self-learn drafts those lessons again later from the start."),
    # --------------------------------------------------------------- asked
    "ask.at_once": _p("asked", "Replies written at the same time",
        "When you ask about something in the inbox, ask for a summary or talk with self-learn on the You page, "
        "self-learn writes at most this many replies at the same time. When you ask for one more, the page tells you "
        "to try again once a reply is finished. With a higher number you can ask more before you have to wait."),
    "pane.max_turns": _p("asked", "Steps for one reply in a lesson's chat",
        "In the chat beside a lesson, the agent may take this many steps, such as reading a file, to answer one "
        "message of yours. At the limit the chat ends and tells you, and you can go on in a new chat. With more steps "
        "the agent can look further before it answers."),
    "pane.max_budget_usd": _p("asked", "Most one chat beside a lesson may use",
        "Self-learn ends a chat beside a lesson or a group of lessons once the chat has used this much, counted at "
        "API prices. The top of the settings page says who pays. You can still read what was said and start a new "
        "chat."),
    # --------------------------------------------------------------- turns
    "sdk.max_budget_usd": _p("turns", "Most one model call may use",
        "Self-learn stops any single call, for whatever job, once the call has used this much, counted at API prices, "
        "and the job goes on as if the call had failed. Empty means no limit. The top of the settings page says who "
        "pays.",
        cost="may"),
    "steward.turns_per_lesson": _p("turns", "Nightly review steps per lesson",
        "In the nightly review self-learn may take this many steps, such as reading a session or a rules file, for "
        "each lesson in the call. At the limit the call fails, and self-learn tries those lessons again."),
    "sdk.max_turns.worker": _p("turns", "Steps for drafting suggestions for new lessons",
        "When drafting is enabled, self-learn may take this many steps in one call, such as reading "
        "a rules file. At the limit the call stops, and self-learn drafts the lessons left over in a later call."),
    "sdk.max_turns.miner": _p("turns", "Steps for the overnight read of your sessions",
        "When self-learn reads one of your sessions for lessons, it may take this many steps, such as looking up an "
        "earlier message. At the limit self-learn takes nothing from that session and reads it again the next night."),
    "sdk.max_turns.analyst": _p("turns", "Steps for the one-off suggestion for a single lesson",
        "When you ask for a suggestion about a single lesson, self-learn may take this many steps, such as reading a "
        "rules file. At the limit you get no suggestion and can ask again."),
    "sdk.max_turns.steward": _p("turns", "Steps for the nightly review",
        "Self-learn uses this number only for a nightly review call that has no limit of its own. Today every such "
        "call takes its limit from “Nightly review steps per lesson”, so changing this number changes nothing."),
    "sdk.max_turns.overseer": _p("turns", "Steps for the weekly check",
        "In the weekly check self-learn may take this many steps in each call, such as reading one of the nightly "
        "review's decisions. At the limit the call fails, and self-learn tries the weekly check again until the tries "
        "allowed are used up."),
    "sdk.max_turns.ask": _p("turns", "Steps for the inbox's “Ask about this” agent",
        "When you ask about something in the inbox, the agent may take this many steps, such as opening the lesson, "
        "to answer. At the limit the answer stops, the page tells you, and you can ask something narrower."),
    # -------------------------------------------------------------- models
    "models.worker": _p("models", "Drafting suggestions", "When drafting is enabled, this model drafts suggestions for new lessons."),
    "models.miner": _p("models", "Overnight read", "The model that reads your sessions and writes lessons."),
    "models.analyst": _p("models", "One-off suggestion", "The model behind the one-off suggestion for a single lesson."),
    "models.steward": _p("models", "Nightly review", "The model that decides lessons each night."),
    "models.overseer": _p("models", "Weekly check", "The model that re-checks decisions and writes the weekly report."),
    "models.ask": _p("models", "Ask about this", "The model that answers your questions in the inbox."),
    "models.summary": _p("models", "Summaries", "The model that writes a summary when you click Summarise this."),
    "occasions.reader_enabled": _p("runs", "Find when lessons applied",
        "Read each night what your agents did, and note where the situation of a lesson came up and how it went. "
        "This is paid for by the accounts in order. Calls on an API key can cost money.", cost="may"),
    "occasions.search_enabled": _p("runs", "Look for lessons not seen lately",
        "Once a week, search the last month of work for the lessons whose situation has not been seen to come up. "
        "Google charges for the embeddings this uses, up to the monthly search embedding limit.", cost="may"),
    "occasions.timeout_secs": _p("time", "Wait for an answer about a lesson",
        "How many seconds to wait for each answer when looking for where a lesson applied."),
    "models.occasions": _p("models", "When lessons applied",
        "The model that reads your agents' work, searches it and checks what was found. Reading and checking are "
        "paid for by the accounts in order. Calls on an API key can cost money.", cost="may"),
    "user_model.enabled": _p("runs", "Getting to know you", "Read your new conversations each night and keep what self-learn knows about you current."),
    "models.user_reader": _p("models", "Reading your conversations", "The model that finds the moments that say something about you."),
    "models.user_distiller": _p("models", "Understanding how you decide", "The model that works out how you decide and answers your questions on the You page."),
    "titles.enabled": _p("runs", "Automatic titles", "Write short titles for lessons and headlines for weekly reports in the background."),
    "models.title": _p("models", "Lesson titles", "The model that writes a short title after a lesson is saved."),
    # ----------------------------------------------------------- attention
    "worker.no_notify": _p("attention", "Quiet drafting's notifications",
        "When drafting is enabled, turn this on to silence its desktop notifications."),
    "attention.terminal": _p("attention", "Terminal for approved work",
        "The terminal an approved change or a login opens in, such as 'alacritty -e'. Empty: your $TERMINAL, else the first one found."),
    # ------------------------------------------------------------- reading
    "miner.transcripts_dir": _p("reading", "Where sessions are",
        "The folder the overnight read scans for Claude Code session transcripts."),
    "miner.mined_scheduled_jobs": _p("reading", "Scheduled jobs to read anyway",
        "Sessions of scheduled jobs are skipped, except the jobs named here, separated by commas."),
    "miner.skip_sessions": _p("reading", "Sessions never read",
        "Session ids the overnight read always skips, separated by commas."),
    "refs.transcript_roots": _p("reading", "Where quoted sessions are looked up",
        "The folders searched, in order, when a lesson's quote is checked against its session."),
    "provenance.disk_cache": _p("reading", "Remember which messages agents sent",
        "To tell your typed words from text an agent sent, self-learn looks through every agent session on this "
        "machine. On, it keeps what it found and only looks again at sessions that changed. Off, it looks "
        "through all of them every time, which is slow enough that the inbox may fail to show an item's background. "
        "Off does not delete what was kept: to start it over, delete the file sends.json under the cache folder's "
        "self-learn/provenance."),
    # ---------------------------------------------------------------- time
    "worker.coalesce_secs": _p("time", "Wait before drafting",
        "When drafting is enabled, it waits this many seconds for more lessons so several can go in one call."),
    "worker.invoke_timeout_secs": _p("time", "Drafting time limit", "When drafting is enabled, one drafting call may run for this many seconds."),
    "worker.repair_timeout_secs": _p("time", "Repair time limit", "When drafting is enabled, one repair round may run for this many seconds."),
    "miner.schedule_time": _p("time", "Overnight read starts at",
        "The time of day, as 24-hour HH:MM like 03:30, when the overnight read of your sessions starts. "
        "It may begin up to 15 minutes later, and a missed night is made up when the machine wakes."),
    "miner.reader_timeout_secs": _p("time", "Overnight read call time limit", "Seconds one model call of the overnight read may run."),
    "analyst.timeout_secs": _p("time", "One-off suggestion time limit", "Seconds the one-off suggestion may run."),
    "steward.timeout_secs": _p("time", "Nightly review call time limit", "Seconds one model call of the nightly review may run."),
    "overseer.timeout_secs": _p("time", "Weekly check time limit",
        "The least time one phase of the weekly check may run; it grows by 30 seconds per case read."),
    "ask.timeout_secs": _p("time", "Ask about this time limit", "Seconds one answer in the inbox may take."),
    "serve.tick_secs": _p("time", "How often jobs are checked", "Seconds between the background service's checks for due jobs."),
    # --------------------------------------------------------------- turns
    # ----------------------------------------------------------- bedrock
    "provider.name": _p("bedrock", "Model provider",
        "anthropic (your Claude login) or bedrock (Amazon Bedrock, which charges for every call). A safety switch.",
        cost="may"),
    "provider.bedrock.region": _p("bedrock", "Bedrock region", "The AWS region for Bedrock calls."),
    "provider.bedrock.profile": _p("bedrock", "Bedrock credentials profile", "The AWS credentials profile for Bedrock calls."),
    "provider.bedrock.models.small_fast": _p("bedrock", "Bedrock small model",
        "The Bedrock model id used for quick side tasks inside a session."),
    # ------------------------------------------------------------ advanced
    "records.disk_cache": _p("advanced", "Remember each lesson's details",
        "Every page and command reads the details at the top of each lesson. On, self-learn keeps a copy of what "
        "it read and only reads a lesson again when its file has changed. Off, it works them all out again every "
        "time, which makes pages and commands slower. Off does not delete what was kept: to start it over, delete "
        "the files under the cache folder's self-learn/records."),
    "sdk.capture_sessions": _p("advanced", "Keep session copies",
        "Self-learn keeps a copy of each model session’s transcript with summarised thinking. While this is "
        "on, self-learn also keeps the newest 30 exchanges of each kind of short job on this machine for 30 "
        "days so you can compare answers in trials."),
    "sdk.event_logs": _p("advanced", "Tool logs kept per job", "How many tool-event log files are kept for each kind of job."),
    "sdk.cli_path": _p("advanced", "Claude Code program", "The Claude Code program to run. Empty: see the next setting."),
    "sdk.prefer_installed_cli": _p("advanced", "Use the installed Claude Code",
        "When no program is set, use the Claude Code installed on this machine instead of the one bundled with the SDK."),
    "sdk.model_cli_floors": _p("advanced", "Claude Code version per model",
        "The oldest Claude Code version each model may run with, as model=version pairs."),
    "ledger.actor": _p("advanced", "This machine's name", "The name recorded on this machine's ledger entries."),
    "ledger.glob_probe_budget_s": _p("advanced", "Path check time limit",
        "Seconds spent checking whether one rule's file pattern matches anything."),
}

for _surface, _job in _JOB.items():
    _TABLE[f"provider.bedrock.models.{_surface}"] = _p("bedrock", f"Bedrock model: {_job}",
        f"The Bedrock model id for {_job}; it replaces the model chosen above when the provider is bedrock.")


def _attention_label(kind: str) -> str:
    words = {
        "hold.credentials": "Login problems",
        "hold.money": "Something would cost money",
        "broken.host": "A project folder is broken",
        "broken.stopped": "The ledger is stopped",
        "broken.job": "A job keeps failing",
        "host.commit-refused": "A project refused a commit",
        "conflict.case-tampered": "A decision file was edited by hand",
        "approved.pending": "Approved work waiting to run",
        "decided.overseer-run": "A weekly check finished",
        "decided.steward-run": "A nightly review finished",
        "decided.always-loaded": "A line every session loads was changed",
        "decided.instruction-line": "A rules file or a project's file was changed",
        "decided.hook-activated": "A hook was turned on",
        "decided.ask-default": "A question was answered by its default",
        "decided.reading": "A reading of you was recorded",
        "decided.grant-use": "Your standing permission was used",
        "decided.registration": "A project was registered",
        "decided.skill": "A skill was written",
        "decided.notice": "A fault was passed to an agent",
        "decided.withdrawn": "A question was withdrawn",
        "decided.approved-done": "Approved work was carried out",
        "decided.ledger-paths": "Ledger files changed by hand",
    }
    return words.get(kind, kind)


def _attention_rows() -> None:
    from .settings import ATTENTION_CODE_KINDS, attention_kind_key

    for kind in ATTENTION_CODE_KINDS:
        _TABLE[f"attention.class.{attention_kind_key(kind)}"] = _p(
            "attention", f"Inbox: {_attention_label(kind)}",
            "Where this kind of item lands: waits for you (needs-you), shows as decided, stays silent, "
            "or follows its kind's default (table). A “Didn't need me” click sets it.")


def plain_for(name: str) -> Plain:
    """The plain words for registry key *name* (KeyError for an unknown one)."""
    return _TABLE[name]


def _check() -> None:
    """Every registry entry has plain words in a known group, and nothing
    here names a key the registry does not have."""
    from .settings import REGISTRY

    _attention_rows()
    names = {s.name for s in REGISTRY}
    missing = sorted(names - _TABLE.keys())
    extra = sorted(_TABLE.keys() - names)
    assert not missing, f"settings without plain words (add them to settings_plain.py): {missing}"
    assert not extra, f"plain words for unknown settings: {extra}"
    bad = sorted(n for n, p in _TABLE.items()
                 if p.group not in GROUP_IDS or not p.label or not p.plain or p.cost not in ("", "may", "yes"))
    assert not bad, f"plain words with an unknown group or cost, or an empty label/plain: {bad}"


_check()
