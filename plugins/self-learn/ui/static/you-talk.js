// A conversation about the "You" page (templates/you_talk.html).
// - Sending: what is typed stays in the box (and in sessionStorage) until
//   the server has taken it; once taken it is kept aside until the talk
//   shows it, and put back in the box if it never arrives.
// - The reply streams in over the app's event stream (channel "talk",
//   relayed by app.js); while it is thought over, the wait is counted.
//   When a turn ends the page asks for the conversation again and swaps
//   its three regions: what was said, the draft, and what it would do.
// - A draft without its predicted effects asks for them at once; effects
//   worked out for an older draft are never shown beside a newer one
//   (the server reads them for the draft on screen only).
// - Ctrl+Enter sends (as the inbox's boxes do); Enter is a new line.
(() => {
  "use strict";
  const page = document.querySelector(".talk-page[data-talk]");
  if (!page) return;
  const disc = page.dataset.talk;
  const base = "/you/talk/" + disc;
  const keys = {say: "talk:" + disc, predict: "outcomes:" + disc};
  const form = page.querySelector("[data-talk-form]");
  const box = document.getElementById("talk-text");
  const sendButton = form.querySelector("[data-talk-send]");
  const said = document.getElementById("talk-said");
  const moved = form.querySelector("[data-draft-moved]");
  const REGIONS = ["talk-log", "talk-draft", "talk-outcomes"];

  // The app reloads a page when the ledger changes; this one keeps itself.
  document.addEventListener("self-learn:refresh", event => event.preventDefault());

  const store = {
    get(key) { try { return sessionStorage.getItem("self-learn.you." + key); } catch { return null; } },
    set(key, value) {
      try {
        if (value) sessionStorage.setItem("self-learn.you." + key, value);
        else sessionStorage.removeItem("self-learn.you." + key);
      } catch { /* the box still holds the text */ }
    },
  };
  const typedKey = box.dataset.talkKey;
  const sentKey = "talk-sent-" + disc;
  const seenKey = "talk-seen-" + disc;
  const flat = text => (text || "").replace(/\s+/g, " ").trim();
  // Paragraphs on the page lose their breaks: compare without any spacing.
  const same = (a, b) => (a || "").replace(/\s+/g, "") === (b || "").replace(/\s+/g, "");

  function tell(text) {
    const live = document.getElementById("talk-announce");
    if (!live) return;
    live.textContent = "";
    setTimeout(() => { live.textContent = text; }, 30);
  }
  function setSaid(text, error) {
    said.textContent = "";
    if (!text) return;
    const line = document.createElement("span");
    line.className = error ? "you-error" : "you-quiet";
    if (error) line.setAttribute("role", "alert");
    line.textContent = text;
    said.append(line);
  }
  function lastYou() {
    const all = page.querySelectorAll("#talk-log [data-you-said]");
    return all.length ? all[all.length - 1].textContent.replace(/^\s*You said:/, "") : "";
  }

  // ------------------------------------------------------------- the box

  const kept = store.get(typedKey);
  if (kept && !box.value) box.value = kept;
  box.addEventListener("input", () => store.set(typedKey, box.value));

  // Opened from the box on the "You" page with words: they were sent, or
  // they wait here in the box.
  const opened = new URLSearchParams(location.search);
  if (opened.get("from") === "box") {
    const words = store.get("talk");
    if (words && !same(words, lastYou()) && !box.value.trim()) {
      box.value = words;
      store.set(typedKey, words);
    }
    store.set("talk", null);
    history.replaceState(null, "", base + location.hash);
  }

  async function call(path, data, method = "POST") {
    try {
      const response = await fetch(base + path, {
        method, credentials: "same-origin", headers: {"HX-Request": "true"},
        body: method === "POST" ? new URLSearchParams(data || {}) : undefined,
      });
      return {ok: response.ok, status: response.status, text: await response.text()};
    } catch {
      return {ok: false, status: 0, text: ""};
    }
  }
  const refusal = r => (r.status === 409 && r.text && !r.text.startsWith("<") ? r.text :
    r.status === 0 ? "The page could not reach self-learn just now." : "That did not work just now.");

  let lastError = null;
  async function send(path, data) {
    if (running) { setSaid("It is still answering. Send this when its answer is in.", true); return; }
    sendButton.disabled = true;
    setSaid("");
    const r = await call(path, data);
    if (!r.ok) {
      sendButton.disabled = false;
      setSaid(refusal(r) + (path === "/say" ? " Your message is still in the box." : ""), true);
      return;
    }
    if (path === "/say") {
      store.set(sentKey, data.words);
      box.value = "";
      store.set(typedKey, null);
    }
    lastError = null;
    if (moved) moved.hidden = true;
    swap(r.text);
    follow(true);
  }

  // The newest words stay in view above the box, unless they have
  // scrolled back to read something earlier.
  function lastSaid() {
    const all = page.querySelectorAll("#talk-log .said");
    return all[all.length - 1];
  }
  function atEnd() {
    const last = lastSaid();
    return !last || last.getBoundingClientRect().bottom <= form.getBoundingClientRect().top + 60;
  }
  function follow(force) {
    const last = lastSaid();
    if (!last || !force) return;
    const gap = last.getBoundingClientRect().bottom - form.getBoundingClientRect().top + 16;
    if (gap > 0) window.scrollBy(0, gap);
  }

  // What it is about stays in sight once its heading has scrolled away.
  const pin = page.querySelector("[data-talk-pin]");
  const about = page.querySelector(".talk-about");
  if (pin && about && "IntersectionObserver" in window) {
    new IntersectionObserver(seen => { pin.hidden = seen[0].isIntersecting; }).observe(about);
  }
  // Not a <form>: the app blocks a form's own submit it does not wire.
  function submit() {
    if (!box.value.trim()) { setSaid("Write something first.", true); box.focus(); return; }
    send("/say", {words: box.value});
  }
  sendButton.addEventListener("click", submit);
  box.addEventListener("keydown", event => {
    if (event.key !== "Enter" || !(event.ctrlKey || event.metaKey)) return;
    event.preventDefault();
    if (!event.repeat && !sendButton.disabled) submit();
  });

  // ------------------------------------------------------------ regions

  function swap(html, only) {
    const t = document.createElement("template");
    t.innerHTML = html;
    for (const id of REGIONS) {
      if (only && !only.includes(id)) continue;
      const fresh = t.content.getElementById(id);
      const old = document.getElementById(id);
      if (fresh && old) old.replaceWith(fresh);
    }
    settle();
  }
  async function refresh(only) {
    const r = await call("/parts", null, "GET");
    if (r.ok) swap(r.text, only);
  }

  // ------------------------------------------------- the reply, as it comes

  let running = false;
  let ticking = null;
  let lastDelta = 0;
  let drafting = false;
  let replyMoved = false;
  let seconds = 0;
  const liveBits = () => {
    const turn = page.querySelector("#talk-log [data-live]");
    return turn && {
      reply: turn.querySelector("[data-live-reply]"),
      words: turn.querySelector("[data-live-words]"),
      secs: turn.querySelector("[data-live-secs]"),
    };
  };
  function watchReply() {
    const log = document.getElementById("talk-log");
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
        bits.words.textContent = "Still working. It may be changing the draft…";
      }
    }, 1000);
  }

  document.addEventListener("self-learn:sse", event => {
    const msg = event.detail || {};
    if (msg.type !== "talk") return;
    if (msg.item === keys.say) {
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
    } else if (msg.item === keys.predict && msg.ev === "end") {
      refresh(["talk-outcomes"]);
    }
  });

  async function ended() {
    clearInterval(ticking);
    running = false;
    const draftWas = document.getElementById("talk-draft").dataset.draft;
    if (replyMoved) staleOutcomes();
    const following = atEnd();
    await refresh();
    follow(following);
    const draftNow = document.getElementById("talk-draft").dataset.draft;
    const reply = page.querySelectorAll("#talk-log .said-it");
    const last = reply.length ? flat(reply[reply.length - 1].textContent.replace(/^It said:/, "")) : "";
    const changed = replyMoved || draftWas !== draftNow;
    if (page.querySelector("#talk-log [data-owed]")) tell("No reply came. Try again sends the same words.");
    else tell((last ? "It said: " + last : "It replied.") + (changed ? " The draft changed." : ""));
    if (changed && moved) {
      const box = document.getElementById("talk-draft").getBoundingClientRect();
      moved.hidden = box.top < window.innerHeight;
    }
    replyMoved = false;
  }

  // What was sent and never arrived goes back in the box.
  function reconcile() {
    const sent = store.get(sentKey);
    if (!sent || running) return;
    store.set(sentKey, null);
    if (same(sent, lastYou())) return;
    if (!box.value.trim()) { box.value = sent; store.set(typedKey, sent); }
    setSaid("It did not take your message" + (lastError ? ": " + lastError : ".") +
      " It is back in the box.", true);
  }

  // ------------------------------------------------ what it would change

  let asked = null;
  function staleOutcomes() {
    const out = document.getElementById("talk-outcomes");
    if (!out || out.dataset.state === "none") return;
    out.dataset.state = "stale";
    out.setAttribute("aria-busy", "true");
    out.querySelectorAll(":scope > :not(h2)").forEach(el => el.remove());
    const wait = document.createElement("p");
    wait.className = "talk-wait";
    wait.textContent = "The draft changed. Working out what the new one would do…";
    out.append(wait);
  }
  async function predict(again) {
    const out = document.getElementById("talk-outcomes");
    const n = out && out.dataset.draft;
    if (!n || (asked === n && !again)) return;
    asked = n;
    const r = await call("/outcomes", {draft: n});
    if (r.ok) swap(r.text, ["talk-outcomes"]);
  }
  let retryWaiting = null;
  function watchOutcomes() {
    const out = document.getElementById("talk-outcomes");
    if (!out) return;
    clearTimeout(retryWaiting);
    if (out.dataset.state === "pending") predict(false);
    else if (out.dataset.state === "waiting") retryWaiting = setTimeout(() => predict(true), 5000);
  }

  // --------------------------------------------- what changed in the draft

  function markDraft() {
    const draft = document.getElementById("talk-draft");
    const n = draft.dataset.draft;
    let seen = null;
    try { seen = JSON.parse(store.get(seenKey) || "null"); } catch { seen = null; }
    const cards = [...draft.querySelectorAll(".change-card")];
    const now = Object.fromEntries(cards.map(c => [c.dataset.key, {sig: c.dataset.sig, name: c.dataset.name}]));
    if (!seen || seen.n !== n) {
      seen = {n, now, prev: seen ? seen.now : null};
      store.set(seenKey, JSON.stringify(seen));
    }
    const prev = seen.prev || {};
    if (!n || !Object.keys(prev).length) return;
    let marked = 0;
    for (const c of cards) {
      const was = prev[c.dataset.key];
      const words = !was ? "New" : was.sig !== c.dataset.sig ? "Changed" : "";
      if (!words) continue;
      marked += 1;
      c.classList.add("draft-fresh");
      const mark = c.querySelector("[data-mark]");
      mark.textContent = words;
      mark.hidden = false;
    }
    const gone = Object.keys(prev).filter(k => !(k in now)).map(k => prev[k].name);
    const since = draft.querySelector("[data-draft-since]");
    if (since && gone.length) {
      since.textContent = "Taken out since your last message: " + gone.join("; ");
      since.hidden = false;
    } else if (since && !marked) {
      since.hidden = true;
    }
  }

  // --------------------------------------------------------- after a swap

  function settle() {
    if (page.querySelector("#talk-log .said")) box.placeholder = "Say more, push back, or ask it something.";
    watchReply();
    markDraft();
    watchOutcomes();
    reconcile();
    const focus = page.querySelector("[data-talk-focus]");
    if (focus) { focus.removeAttribute("data-talk-focus"); focus.focus(); }
  }

  // A safety net for a dropped event stream: what is running, from memory.
  setInterval(async () => {
    const out = document.getElementById("talk-outcomes");
    const predicting = out && ["running", "stale"].includes(out.dataset.state);
    if (!running && !predicting) return;
    const r = await call("/live", null, "GET");
    if (!r.ok) return;
    let state;
    try { state = JSON.parse(r.text); } catch { return; }
    const bits = liveBits();
    if (running && !state.say.running) ended();
    else if (running && bits && state.say.text.length > bits.reply.textContent.length) {
      bits.reply.textContent = state.say.text;
      bits.secs.textContent = "";
    }
    if (predicting && !state.outcomes.running && out.dataset.state === "running") refresh(["talk-outcomes"]);
  }, 4000);

  // ------------------------------------------------------------- buttons

  let arming = null;
  page.addEventListener("click", async event => {
    const button = event.target.closest("button");
    if (!button || button.disabled) return;
    if (button.matches("[data-talk-retry]")) {
      button.disabled = true;
      await send("/retry", {});
      button.disabled = false;
    } else if (button.matches("[data-talk-stop]")) {
      button.disabled = true;
      const r = await call("/stop", {});
      if (r.ok) swap(r.text);
    } else if (button.matches("[data-talk-predict]")) {
      predict(true);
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
      const act = button.dataset.talkPost;
      if (act === "clear" && arming !== button) {
        // Emptying cannot be taken back: one more press says so.
        arming = button;
        button.dataset.was = button.textContent;
        button.textContent = "Yes, empty it";
        setTimeout(() => {
          if (arming === button) { button.textContent = button.dataset.was; arming = null; }
        }, 5000);
        return;
      }
      arming = null;
      button.disabled = true;
      const r = await call("/" + act, act === "apply" ? {draft: button.dataset.draftN} : {});
      if (r.ok) swap(r.text);
      else { button.disabled = false; setSaid(refusal(r), true); }
    }
  });

  settle();
  if (!location.hash && page.querySelectorAll("#talk-log .said").length > 2) follow(true);
})();
