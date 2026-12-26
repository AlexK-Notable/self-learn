// A conversation about what self-learn has concluded, wherever it stands: on its
// own page (static/you-talk-page.js) or inside another (a finding's).
//
//   const talk = SelfLearnTalk.mount(root, {disc, about, ref, view, onSwap, words, version});
//   talk.unmount();
//
// Nothing is bound until it is mounted, and unmount() takes back every listener
// and timer; what is still on its way then changes nothing on the page. The app
// does not reload a page while a conversation is mounted on it.
// - disc: the conversation, or null when there is none yet; the first words sent
//   then start the one about *about* and *ref*, and stay on this page.
// - view: "panel" for the answers of partials/you_panel_parts.html.
// - onSwap({disc, regions, running, draft, moved}) after each time the
//   conversation was drawn again: which regions, whether a reply is being
//   written, the draft's number or null, and whether it is another draft.
// - version: which version of a finding stands on the page. Words are not sent
//   when there is another by now.
// - words: put in the box when it is empty and they are not what was said last.
//
// In root (all but the form may be missing):
//   [data-talk-form] with a <textarea>, [data-talk-send], [data-talk-line] (what
//   went wrong), [data-draft-moved] (a pointer to a draft out of sight);
//   [data-talk-announce], an aria-live region;
//   [data-talk-region=NAME], each replaced whole by the answer's of that name.
//   With a disc, what stands in them must be that conversation as it is now, or
//   one of them says data-talk-load and it is asked for when mounted; until it
//   has come, no button in them does anything. unmount() empties them.
// In the answer's regions, as partials/you_talk.html has them:
//   log: data-running and data-seconds; [data-you-said], .said-it, [data-owed];
//     [data-live] with [data-live-reply], [data-live-words], [data-live-secs];
//   draft: data-draft; .change-card with data-key, data-sig, data-name and a
//     [data-mark]; [data-draft-since];
//   outcomes: data-state and data-draft; [data-out] with [data-out-situation],
//     [data-out-then]; anywhere, [data-talk-focus];
//   buttons: [data-talk-retry], [data-talk-stop], [data-talk-predict],
//     [data-take], [data-talk-post=apply|clear|undo] with data-draft-n.
//
// - Sending: what is typed stays in the box, and is kept (a finding's under the
//   finding, any other under its conversation) until the server has taken it;
//   once taken it is kept aside until the talk shows it, and put back if it
//   never arrives. A message on its way belongs to the subject and not to the
//   mount: who comes back before its answer finds it still going.
// - An answer older than what is shown is dropped (`since`), so a slow read
//   cannot undo what an act has shown since.
// - The reply streams in over the app's event stream (channel "talk",
//   relayed by app.js); while it is thought over, the wait is counted.
//   When a turn ends the regions are asked for again.
// - A draft without its predicted effects asks for them by itself once and
//   never again (`next`); after that a button does. Effects worked out for an older draft are never shown beside a
//   newer one (the server reads them for the draft on screen only).
// - Ctrl+Enter sends (as the inbox's boxes do); Enter is a new line.
window.SelfLearnTalk = (() => {
  "use strict";
  // Kept in memory too, which counts: the browser may refuse to store.
  const memory = new Map();
  const store = {
    get(key) {
      if (memory.has(key)) return memory.get(key);
      try { return sessionStorage.getItem("self-learn.you." + key); } catch { return null; }
    },
    set(key, value) {
      memory.set(key, value || null);
      try {
        if (value) sessionStorage.setItem("self-learn.you." + key, value);
        else sessionStorage.removeItem("self-learn.you." + key);
      } catch { /* memory has it */ }
    },
  };
  // By subject: the message on its way, and the conversation its start opened.
  const going = new Map();
  const opened = new Map();
  // The drafts whose effects this page has asked for, as "conversation draft".
  const asked = new Set();
  const flat = text => (text || "").replace(/\s+/g, " ").trim();
  // Paragraphs on the page lose their breaks: compare without any spacing.
  const same = (a, b) => (a || "").replace(/\s+/g, "") === (b || "").replace(/\s+/g, "");
  // Both call self-learn by its name. A page of its own has a draft beside the
  // conversation; a panel speaks of the changes to its finding.
  const SAYS = {
    page: {
      answering: "Self-learn is still answering. Send this when the answer is in.",
      lost: "Your message did not reach self-learn", back: " You will find it in the box again.",
      said: "Self-learn said: ", replied: "Self-learn replied.",
      working: "Still working. Self-learn may be changing the draft…", more: "Say more, push back, or ask self-learn something.",
      unknown: "Self-learn did not work this out.", aside: "Self-learn set this aside to answer you.",
      error: "you-error", quiet: "you-quiet", button: "you-act",
    },
    panel: {
      answering: "Self-learn is still answering. Send this when the answer is in.",
      lost: "Your message did not arrive", back: " You will find it in the box again.",
      said: "Self-learn said: ", replied: "Self-learn replied.",
      working: "Still working, perhaps on the changes…", more: null,
      unknown: "Self-learn did not work this out.", aside: "Self-learn set this aside to answer you.",
      error: "find-error", quiet: "side-empty", button: "find-send find-send-quiet",
    },
  };

  // What to do about the predicted effects of the draft on the page: from what
  // stands there, whether this page has asked for them (`asked`), and what it
  // knows of that request (*is*). "send" only for a draft never asked for.
  //
  //   *is*                 pending       waiting, aside   failed, offered
  //   (not asked for)      send          offer            rest
  //   going                rest          rest             rest
  //   sent                 read later    read later       read later
  //   room, nothing        offer         offer            rest
  //   known, doubt, none   read later    offer            rest
  //
  // Anything else on the page (none, running, stale, ready): rest.
  // going: no answer yet. sent: taken or lost, and nothing read since. room:
  // refused for want of it. known: what stands on the page is what became of it.
  // doubt, nothing: read once, twice, and the server knows of no prediction.
  function next(state, asked, is) {
    if (["none", "running", "stale", "ready"].includes(state) || is === "going") return "rest";
    if (state === "pending" && !asked) return "send";
    if (is === "sent") return "read later";
    if (state === "waiting" || state === "aside") return "offer";
    if (state !== "pending") return "rest";
    return is === "room" || is === "nothing" ? "offer" : "read later";
  }

  function mount(root, {disc = null, about = "all", ref = null, view = null, onSwap = null, words = null, version = null} = {}) {
    const listening = new AbortController();
    const on = (target, name, act) => target.addEventListener(name, act, {signal: listening.signal});
    let gone = false;
    const says = SAYS[view === "panel" ? "panel" : "page"];
    const query = view ? "?view=" + encodeURIComponent(view) : "";
    const form = root.querySelector("[data-talk-form]");
    const box = form.querySelector("textarea");
    const sendButton = form.querySelector("[data-talk-send]");
    const said = form.querySelector("[data-talk-line]");
    const moved = form.querySelector("[data-draft-moved]");
    const region = name => root.querySelector(`[data-talk-region="${name}"]`);
    const regions = () => [...root.querySelectorAll("[data-talk-region]")];

    // A finding has one conversation for good, so its text is the finding's from
    // before there is one. Anything else can be talked over again and again.
    const typedKey = "talk-" + (about === "finding" || !disc ? about + (ref ? "-" + ref : "") : disc);
    const found = !disc && opened.get(typedKey);
    if (found) disc = found;
    // Whether what stands in the regions is this conversation.
    let mine = !!disc && !found && !regions().some(r => r.hasAttribute("data-talk-load"));

    const clocks = new Set();
    function later(act, ms) {
      const clock = setTimeout(() => { clocks.delete(clock); act(); }, ms);
      clocks.add(clock);
      return clock;
    }
    function never(clock) { clearTimeout(clock); clocks.delete(clock); }
    const sentKey = () => "talk-sent-" + disc;
    const seenKey = () => "talk-seen-" + disc;

    function tell(text) {
      const live = root.querySelector("[data-talk-announce]");
      if (!live) return;
      live.textContent = "";
      later(() => { live.textContent = text; }, 30);
    }
    function setSaid(text, error) {
      if (!said) return;
      said.textContent = "";
      if (!text) return;
      const line = document.createElement("span");
      line.className = error ? "you-error" : "you-quiet";
      if (error) line.setAttribute("role", "alert");
      line.textContent = text;
      said.append(line);
    }
    function lastYou() {
      const all = root.querySelectorAll("[data-you-said]");
      return all.length ? all[all.length - 1].textContent.replace(/^\s*You said:/, "") : "";
    }

    // The app reloads a page when the ledger changes; this one keeps itself.
    on(document, "self-learn:refresh", event => event.preventDefault());

    // ----------------------------------------------------------- the box

    const kept = store.get(typedKey);
    if (kept) box.value = kept;
    else if (words && !box.value.trim() && !same(words, lastYou())) {
      box.value = words;
      store.set(typedKey, words);
    }
    on(box, "input", () => store.set(typedKey, box.value));

    // Without access nothing is asked for again: the owner has to open the
    // app anew. Their last message may have arrived all the same.
    let shut = false;
    const SHUT = "This page can no longer reach self-learn. Open self-learn from the tray, then reload this page.";
    async function call(path, data, method = "POST") {
      const r = await ask(path, data, method);
      if (r.ok) shut = false;
      if (r.status === 403 && !gone && !shut) {
        shut = true;
        never(waiting);
        never(asking);
        setSaid((waitsFor && disc && store.get(sentKey()) ? "Your last message arrived. " : "") + SHUT, true);
        waitsFor = said ? said.textContent : "";
      }
      return r;
    }
    async function ask(path, data, method) {
      try {
        const response = await fetch(path, {
          method, credentials: "same-origin", headers: {"HX-Request": "true"},
          body: method === "POST" ? new URLSearchParams(data || {}) : undefined,
        });
        return {ok: response.ok, status: response.status, text: await response.text(),
                disc: response.headers.get("X-Self-Learn-Talk")};
      } catch {
        return {ok: false, status: 0, text: "", disc: null};
      }
    }
    const step = (name, data, method) => call("/you/talk/" + disc + "/" + name + query, data, method);
    const refusal = r => (r.status === 409 && r.text ? r.text :
      r.status === 403 ? SHUT :
      r.status === 0 ? "The page could not reach self-learn just now." : "That did not work just now.");

    // Which answers are news. Every question gets the next number; `since` holds,
    // for each region, the last one whose answer it shows. What an act answers is
    // always shown, and makes every read asked for until then old.
    let questions = 0;
    let floor = 0;
    const since = new Map();
    const reading = () => { questions += 1; return questions; };
    const news = (name, number) => number > Math.max(floor, since.get(name) || 0);
    function acted(html) {
      floor = questions;
      swap(html, null, null);
    }
    // An act's answer, when it was taken: the conversation, or a word that it
    // could not be read, and then only the read is made again.
    function taken(r) {
      if (r.status !== 202) { acted(r.text); return; }
      floor = questions;
      wait(r.text);
    }

    // Asks for the conversation until it comes, saying why it is not there.
    let waiting = null;
    let waitsFor = "";
    function wait(text) {
      setSaid(text, true);
      waitsFor = text;
      never(waiting);
      waiting = later(load, 3000);
    }
    async function load() {
      const number = reading();
      const r = await step("parts", null, "GET");
      if (gone || number <= floor) return;
      if (r.ok) swap(r.text, null, number);
      else if (r.status === 404) setSaid(r.text, true);
      else if (!shut) wait(waitsFor || (r.status === 503 ? r.text : refusal(r)));
    }

    let lastError = null;
    // One message at a time for a subject, whoever has it mounted. What must be
    // remembered of it is done here, with or without a page to show it on.
    function send(name, data) {
      if (running || going.has(typedKey)) { setSaid(says.answering, true); return null; }
      const message = {words: data.words || null};
      message.answer = (disc ? step(name, data) :
        call("/you/talk/start" + query, {about, ...(ref ? {ref} : {}), ...data, stay: "1"})).then(r => {
        going.delete(typedKey);
        const where = r.disc || disc;
        if (r.disc && about === "finding") opened.set(typedKey, r.disc);
        if (r.ok && message.words) {
          store.set("talk-sent-" + where, message.words);
          // Still what was sent: they may have gone on typing.
          if (store.get(typedKey) === message.words) store.set(typedKey, null);
        }
        return r;
      });
      going.set(typedKey, message);
      return follows(message);
    }
    async function follows(message) {
      sendButton.disabled = true;
      setSaid("");
      const r = await message.answer;
      if (gone) return;
      // Named even when the words were refused: the next try goes on in it.
      if (r.disc) disc = r.disc;
      if (!r.ok) {
        sendButton.disabled = running;
        setSaid(refusal(r) + (message.words ? " Your message is still in the box." : ""), true);
        if (disc && !mine && !waiting && !shut) later(load, 0);
        return;
      }
      if (message.words && box.value === message.words) box.value = "";
      lastError = null;
      if (moved) moved.hidden = true;
      taken(r);
      follow(true);
    }

    // On its own page the newest words stay in view above the box, unless they
    // have scrolled back to read something earlier. A panel does not scroll.
    function lastSaid() {
      const all = root.querySelectorAll('[data-talk-region="log"] .said');
      return all[all.length - 1];
    }
    function atEnd() {
      const last = lastSaid();
      return !last || last.getBoundingClientRect().bottom <= form.getBoundingClientRect().top + 60;
    }
    function follow(force) {
      const last = lastSaid();
      if (!last || !force || view === "panel") return;
      const gap = last.getBoundingClientRect().bottom - form.getBoundingClientRect().top + 16;
      if (gap > 0) window.scrollBy(0, gap);
    }

    // Not a <form>: the app blocks a form's own submit it does not wire.
    function submit() {
      if (!box.value.trim()) { setSaid("Write something first.", true); box.focus(); return; }
      store.set(typedKey, box.value);
      send("say", {words: box.value, ...(version === null ? {} : {version: String(version)})});
    }
    on(sendButton, "click", submit);
    on(box, "keydown", event => {
      if (event.key !== "Enter" || !(event.ctrlKey || event.metaKey)) return;
      event.preventDefault();
      if (!event.repeat && !sendButton.disabled) submit();
    });

    // ---------------------------------------------------------- regions

    let draftWas = region("draft")?.dataset.draft || "";
    // Puts in place what *html* has of the regions, those in *only*, as the
    // answer to question *number*, or to an act (null).
    function swap(html, only, number) {
      const t = document.createElement("template");
      t.innerHTML = html;
      const names = [];
      for (const fresh of t.content.querySelectorAll("[data-talk-region]")) {
        const name = fresh.dataset.talkRegion;
        const old = region(name);
        if (!old || (only && !only.includes(name))) continue;
        if (number !== null && !news(name, number)) continue;
        old.replaceWith(fresh);
        since.set(name, number === null ? questions : number);
        names.push(name);
      }
      if (names.includes("log")) {
        mine = true;
        never(waiting);
        waiting = null;
        if (waitsFor && said && said.textContent === waitsFor) setSaid("");
        waitsFor = "";
      }
      if (names.includes("outcomes")) heard(number);
      settle(names.includes("log"));
      const draft = region("draft")?.dataset.draft || "";
      const another = draft !== draftWas;
      draftWas = draft;
      if (names.length && onSwap) {
        onSwap({disc, regions: names, running, draft: draft ? Number(draft) : null, moved: another});
      }
      return {names, another};
    }
    async function refresh(only) {
      const number = reading();
      const r = await step("parts", null, "GET");
      if (gone || !r.ok) return null;
      return swap(r.text, only, number);
    }

    // ------------------------------------------------ the reply, as it comes

    let running = false;
    let ticking = null;
    let lastDelta = 0;
    let drafting = false;
    let replyMoved = false;
    let seconds = 0;
    const liveBits = () => {
      const turn = root.querySelector("[data-live]");
      return turn && {
        reply: turn.querySelector("[data-live-reply]"),
        words: turn.querySelector("[data-live-words]"),
        secs: turn.querySelector("[data-live-secs]"),
      };
    };
    function watchReply() {
      const log = region("log");
      const now = !!(log && log.hasAttribute("data-running"));
      sendButton.disabled = now;
      clearInterval(ticking);
      running = now;
      if (!now) return;
      seconds = Number(log.dataset.seconds) || 0;
      drafting = false;
      lastDelta = 0;
      ticking = setInterval(() => {
        const bits = liveBits();
        if (!bits) return;
        seconds += 1;
        if (!bits.reply.textContent) bits.secs.textContent = seconds + " s";
        else if (!drafting && lastDelta && Date.now() - lastDelta > 2500) {
          bits.words.textContent = says.working;
        }
      }, 1000);
    }

    on(document, "self-learn:sse", event => {
      const msg = event.detail || {};
      if (msg.type !== "talk" || !disc) return;
      if (msg.item === "talk:" + disc) {
        const bits = liveBits();
        if (msg.ev === "delta" && bits && typeof msg.text === "string") {
          const following = atEnd();
          bits.reply.append(msg.text);
          follow(following);
          bits.secs.textContent = "";
          lastDelta = Date.now();
          if (!drafting) bits.words.textContent = "Writing…";
        } else if (msg.ev === "drafting") {
          drafting = true;
          if (bits) bits.words.textContent = "Getting the draft right…";
        } else if (msg.ev === "done") {
          replyMoved = !!msg.moved;
        } else if (msg.ev === "error") {
          lastError = msg.message || null;
        } else if (msg.ev === "end") {
          ended();
        }
      } else if (msg.item === "outcomes:" + disc && msg.ev === "end") {
        refresh(["outcomes"]);
      }
    });

    async function ended() {
      clearInterval(ticking);
      running = false;
      if (replyMoved) staleOutcomes();
      const following = atEnd();
      const now = await refresh();
      if (gone) return;
      if (!now || !now.names.includes("log")) { running = running || !now; return; }  // the fallback below asks again
      follow(following);
      const reply = root.querySelectorAll('[data-talk-region="log"] .said-it');
      const last = reply.length ? flat(reply[reply.length - 1].textContent.replace(/^\s*(It|Self-learn) said:/, "")) : "";
      const changed = replyMoved || now.another;
      if (root.querySelector("[data-owed]")) tell("Self-learn did not reply. Try again sends the same words.");
      else tell((last ? says.said + last : says.replied) + (changed ? " The draft changed." : ""));
      if (changed && moved && region("draft")) {
        moved.hidden = region("draft").getBoundingClientRect().top < window.innerHeight;
      }
      replyMoved = false;
    }

    // What was sent and never arrived goes back in the box.
    function reconcile() {
      const sent = mine && store.get(sentKey());
      if (!sent || running || going.has(typedKey)) return;
      store.set(sentKey(), null);
      if (same(sent, lastYou())) return;
      if (!box.value.trim()) { box.value = sent; store.set(typedKey, sent); }
      setSaid(says.lost + (lastError ? ": " + lastError : ".") + says.back, true);
    }

    // ---------------------------------------------- what it would change

    // By draft number, what is known of the request for its effects: {is, at},
    // *is* as `next` has it, at the number of the question. One clock, for the
    // draft on the page.
    const asks = new Map();
    let asking = null;
    function watchOutcomes() {
      never(asking);
      const out = region("outcomes");
      const n = out && out.dataset.draft;
      if (!mine || shut || !n) return;
      const what = next(out.dataset.state, asked.has(disc + " " + n), asks.get(n)?.is);
      if (what === "send") predict(n);
      else if (what === "read later") asking = later(look, 3000);
      else if (what === "offer") offer(out, asks.get(n)?.is);
    }
    async function predict(n) {
      const record = {is: "going", at: reading()};
      asks.set(n, record);
      asked.add(disc + " " + n);
      const r = await step("outcomes", {draft: n});
      if (gone) return;
      record.is = r.status === 409 ? "room" : "sent";
      if (r.status === 200 && swap(r.text, ["outcomes"], record.at).names.length) return;
      if (r.status === 409 || shut) watchOutcomes();
      else look();
    }
    async function look() {
      if (!await refresh(["outcomes"]) && !gone) watchOutcomes();
    }
    // Fresh effects stand on the page, whoever asked for them.
    function heard(number) {
      const {state, draft} = region("outcomes").dataset;
      const {is, at} = asks.get(draft) || {is: null, at: 0};
      if (is === "going" || (number !== null && number < at)) return;
      const now = state === "waiting" ? "room" : state !== "pending" ? "known" :
        is === "room" ? "room" : is === "doubt" || is === "nothing" ? "nothing" : "doubt";
      asks.set(draft, {is: now, at});
    }
    function draw(out, state, className, text) {
      out.dataset.state = state;
      out.querySelectorAll(":scope > :not(h2)").forEach(el => el.remove());
      const line = document.createElement("p");
      line.className = className;
      line.textContent = text;
      out.append(line);
      return line;
    }
    function staleOutcomes() {
      const out = region("outcomes");
      if (!out || !out.dataset.state || out.dataset.state === "none") return;
      draw(out, "stale", "talk-wait", "The draft changed. Self-learn is working out what the new one would change…");
      out.setAttribute("aria-busy", "true");
      watchOutcomes();
    }
    // Says why there is nothing, and leaves asking for it to them.
    function offer(out, is) {
      const [why, failed] = is === "room" ? ["Two other answers are being written elsewhere just now.", false] :
        out.dataset.state === "aside" ? [says.aside, false] : [says.unknown, true];
      draw(out, "offered", failed ? says.error : says.quiet, why).setAttribute("role", failed ? "alert" : "status");
      out.removeAttribute("aria-busy");
      const button = document.createElement("button");
      button.type = "button";
      button.className = says.button;
      button.setAttribute("data-talk-predict", "");
      button.textContent = failed ? "Try again" : "Work out what this draft would change";
      out.append(button);
    }

    // ------------------------------------------- what changed in the draft

    function markDraft() {
      const draft = region("draft");
      const n = draft && draft.dataset.draft;
      if (n === null || n === undefined || !mine) return;
      let seen = null;
      try { seen = JSON.parse(store.get(seenKey()) || "null"); } catch { seen = null; }
      const cards = [...draft.querySelectorAll(".change-card")];
      const now = Object.fromEntries(cards.map(c => [c.dataset.key, {sig: c.dataset.sig, name: c.dataset.name}]));
      if (!seen || seen.n !== n) {
        seen = {n, now, prev: seen ? seen.now : null};
        store.set(seenKey(), JSON.stringify(seen));
      }
      const prev = seen.prev || {};
      if (!n || !Object.keys(prev).length) return;
      let marked = 0;
      for (const c of cards) {
        const was = prev[c.dataset.key];
        const how = !was ? "New" : was.sig !== c.dataset.sig ? "Changed" : "";
        if (!how) continue;
        marked += 1;
        c.classList.add("draft-fresh");
        const mark = c.querySelector("[data-mark]");
        if (!mark) continue;
        mark.textContent = how;
        mark.hidden = false;
      }
      const out = Object.keys(prev).filter(k => !(k in now)).map(k => prev[k].name);
      const since = draft.querySelector("[data-draft-since]");
      if (since && out.length) {
        since.textContent = "Taken out since your last message: " + out.join("; ");
        since.hidden = false;
      } else if (since && !marked) {
        since.hidden = true;
      }
    }

    // ------------------------------------------------------- after a swap

    function settle(logged) {
      if (says.more && root.querySelector('[data-talk-region="log"] .said')) box.placeholder = says.more;
      watchReply();
      markDraft();
      watchOutcomes();
      if (logged) reconcile();
      const focus = root.querySelector("[data-talk-focus]");
      if (focus) { focus.removeAttribute("data-talk-focus"); focus.focus(); }
    }

    // A safety net for a dropped event stream: what is running, from memory.
    const net = setInterval(async () => {
      const out = region("outcomes");
      const working = out && ["running", "stale"].includes(out.dataset.state);
      if (!mine || shut || (!running && !working)) return;
      const r = await step("live", null, "GET");
      if (gone || !r.ok) return;
      let state;
      try { state = JSON.parse(r.text); } catch { return; }
      const bits = liveBits();
      if (running && !state.say.running) ended();
      else if (running && bits && state.say.text.length > bits.reply.textContent.length) {
        bits.reply.textContent = state.say.text;
        bits.secs.textContent = "";
      }
      if (working && !state.outcomes.running && out.dataset.state === "running") refresh(["outcomes"]);
    }, 4000);

    // ----------------------------------------------------------- buttons

    let arming = null;
    function disarm() {
      if (!arming) return;
      never(arming.clock);
      arming.button.textContent = arming.was;
      arming = null;
    }
    // Does an act of the conversation. The button is this page's to press again
    // only if it still stands here when the answer comes.
    async function act(button, name, data) {
      button.disabled = true;
      const r = await step(name, data || {});
      if (gone) return;
      if (r.ok) { taken(r); return; }
      if (root.contains(button)) button.disabled = false;
      setSaid(refusal(r), true);
    }
    on(root, "click", async event => {
      const button = event.target.closest("button");
      if (!button || button.disabled || !mine) return;
      if (button.matches("[data-talk-retry]")) {
        button.disabled = true;
        await send("retry", {});
        if (!gone && root.contains(button)) button.disabled = false;
      } else if (button.matches("[data-talk-stop]")) {
        act(button, "stop");
      } else if (button.matches("[data-talk-predict]")) {
        // Theirs to ask for again: as if it had not been.
        const out = region("outcomes");
        asked.delete(disc + " " + out.dataset.draft);
        asks.delete(out.dataset.draft);
        shut = false;
        draw(out, "pending", "talk-wait", "Self-learn is working out what this draft would change…");
        out.setAttribute("aria-busy", "true");
        watchOutcomes();
      } else if (button.matches("[data-take]")) {
        const example = button.closest("[data-out]");
        const situation = flat(example.querySelector("[data-out-situation]").textContent);
        const then = flat(example.querySelector("[data-out-then]").textContent);
        const quote = "On “" + situation + "”, with this change: “" + then + "”\n\n";
        box.value = box.value.trim() ? box.value.trimEnd() + "\n\n" + quote : quote;
        store.set(typedKey, box.value);
        box.focus();
        box.setSelectionRange(box.value.length, box.value.length);
        box.scrollIntoView({block: "nearest"});
        tell("The example is in your message. Add what you think of it, then send.");
      } else if (button.matches("[data-talk-post]")) {
        const name = button.dataset.talkPost;
        const sure = arming && arming.button === button;
        disarm();
        if (name === "clear" && !sure) {
          // Emptying cannot be taken back: one more press says so.
          arming = {button, was: button.textContent, clock: later(disarm, 5000)};
          button.textContent = "Yes, empty it";
          return;
        }
        act(button, name, name === "apply" ? {draft: button.dataset.draftN} : {});
      }
    });

    const message = going.get(typedKey);
    if (disc && !mine) {
      // Until the conversation is here, what stands in its place is not it.
      for (const r of regions()) r.querySelectorAll("button").forEach(b => { b.disabled = true; });
    }
    settle(mine);
    if (message) follows(message);
    else if (disc && !mine) load();
    if (!location.hash && root.querySelectorAll('[data-talk-region="log"] .said').length > 2) follow(true);

    return {
      unmount() {
        if (gone) return;
        gone = true;
        disarm();
        listening.abort();
        clearInterval(ticking);
        clearInterval(net);
        clocks.forEach(clearTimeout);
        clocks.clear();
        // The next conversation may be given the same elements. What was typed
        // for this one is kept, and nothing of it is left to read or press.
        box.value = "";
        sendButton.disabled = false;
        setSaid("");
        if (moved) moved.hidden = true;
        for (const r of regions()) {
          r.replaceChildren();
          for (const mark of ["running", "seconds", "owed", "draft", "state"]) delete r.dataset[mark];
          r.removeAttribute("aria-busy");
          r.setAttribute("data-talk-load", "");
        }
      },
    };
  }
  return {mount, next};  // next: for its test
})();
