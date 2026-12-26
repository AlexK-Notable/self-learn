// The findings page (templates/you_findings.html): the headlines, and of the open
// finding which evidence is shown, stepping through what does not fit, and the
// conversation about it in the same panel (static/you-talk.js, static/you-fit.js).
(() => {
  "use strict";
  const frame = document.querySelector(".find-frame");
  const panel = document.querySelector("[data-finding]");
  // What the server drew of each part that is asked for again.
  const drawn = new Map([...document.querySelectorAll("[data-now]")].map(part => [part, part.innerHTML]));
  const all = (what, within = panel) => [...within.querySelectorAll(what)];
  const seen = element => !!element && element.getClientRects().length > 0;
  const off = button => button.getAttribute("aria-disabled") === "true";
  const press = (buttons, chosen) => buttons.forEach(b => b.setAttribute("aria-pressed", String(b === chosen)));

  // -------------------------------- how high the list and the panel may be
  // With the longest words a page is one and a half screens of 900: what stands
  // above the two and below them is taken off. In the panel the middle gives
  // way, and the list is stepped through by whole headlines.
  const MOST = 1346;
  function limit() {
    const foot = document.querySelector("body > footer");
    const below = (foot ? foot.offsetHeight : 0) + parseFloat(getComputedStyle(frame.querySelector(".find-panel")).marginBottom);
    frame.style.setProperty("--most", Math.floor(MOST - below - frame.getBoundingClientRect().top - scrollY) + "px");
  }
  limit();
  addEventListener("resize", limit);

  // ------------------------------------------------------------- stepping
  // The stepping script says "Earlier" and "Later", which are a conversation's
  // words; quotations stand newest first. What a step begins in the middle of
  // is named above it.
  function step(region, at, named) {
    const fitted = SelfLearnFit.fit(region, {at});
    const look = () => {
      if (named) {
        const [back, on] = all(".fit-step", region);
        if (back && back.textContent !== named[0]) { back.textContent = named[0]; on.textContent = named[1]; }
      }
      carry(region);
      if (region.matches(".side-holds")) row(region.closest("[data-view]"));
    };
    const watch = new MutationObserver(look);
    watch.observe(region, {childList: true, characterData: true, subtree: true, attributes: true, attributeFilter: ["style", "class"]});
    look();
    return {to: where => { fitted.to(where); look(); }, stop() { watch.disconnect(); fitted.stop(); }};
  }
  function carry(region) {
    const at = region.matches(".ex-main") ? region.parentNode : region.parentNode.closest(".side-view, .mid-said");
    const slot = at && [...at.children].find(e => e.matches("[data-carry-slot]"));
    if (!slot || region.matches(".ex-side") || region.matches(".ex") && !region.matches(".on")) return;
    const text = document.createTreeWalker(region, NodeFilter.SHOW_TEXT);
    let first = null;
    while (!first && text.nextNode()) {
      const home = text.currentNode.parentElement;
      if (text.currentNode.data.trim() && seen(home) && !home.closest(".fit-bar")) first = home;
    }
    let from = first && first.closest("[data-carry]");
    // A side's name is also in the legend beside the pie.
    while (from && region.contains(from) && (seen(from.querySelector("[data-carry-who]")) || seen(region.querySelector(".pie")))) {
      from = from.parentElement.closest("[data-carry]");
    }
    const said = from && region.contains(from) ? from.dataset.carry + ", continued" : "";
    if (slot.textContent !== said) slot.textContent = said;
  }

  // The list, from the step on which the open finding is.
  const list = frame.querySelector(".find-heads-in");
  step(list, "first", ["Previous", "Next"]);
  for (let on; (on = list.querySelector(".fit-step:last-of-type")) && !off(on) && !seen(list.querySelector("[aria-current]") || list);) on.click();
  if (!panel) return;

  const mid = panel.querySelector("[data-mid]");
  const box = panel.querySelector("textarea");
  // Which came of a move just now is said this once: from here on the page is
  // the finding's own, and what it says is how things stand.
  if (location.search) history.replaceState(history.state, "", location.pathname);

  // The evidence shown. In a low or narrow room its two halves stand one above
  // the other and are stepped through as one; and when its legend is too high to
  // stand beside the pie, the chosen row of it stands there as well.
  const evidence = panel.querySelector('[data-view="evidence"]');
  let fits = [];
  let laid = "";
  function lay(again) {
    const exhibit = evidence.querySelector(".ex.on");
    const size = evidence.clientWidth + "x" + evidence.clientHeight + mid.classList.contains("talking");
    if (!exhibit || !seen(exhibit) || (laid === size && !again)) return;
    laid = size;
    fits.forEach(f => f.stop());
    exhibit.classList.remove("low", "apart");
    const high = exhibit.clientHeight, wide = matchMedia("(min-width: 701px)").matches;
    exhibit.classList.toggle("stacked", mid.classList.contains("talking") || (wide && high < 260));
    const stacked = exhibit.classList.contains("stacked");
    exhibit.classList.toggle("low", stacked && high < 200);
    const side = exhibit.querySelector(".ex-side"), key = exhibit.querySelector(".pie-key");
    exhibit.classList.toggle("apart", !!key && (stacked || wide) && side.scrollHeight > (stacked ? high - 34 : side.clientHeight + 1));
    const named = ["Previous part", "Next part"];
    fits = stacked ? [step(exhibit, "first", named)] : all(".ex-side, .ex-main", exhibit).map(part => step(part, "first", named));
  }
  const talk = step(panel.querySelector(".mid-talk"), "last");
  const sides = new Map(all(".side-holds").map(part => [part.closest("[data-view]"), step(part, "first")]));

  // --------------------------- the changes and the examples, part after part
  // One row for both: through the parts of this one, and then on to the next.
  function row(view) {
    const bar = view.querySelector("[data-one-bar]"), what = bar.dataset.oneBar;
    const items = all("[data-one]", view), at = items.findIndex(item => item.classList.contains("on"));
    const part = view.querySelector(".fit-count"), [page, pages] = part ? part.textContent.split(" of ").map(Number) : [1, 1];
    const name = what[0].toUpperCase() + what.slice(1);
    const say = [items.length > 1 && `${name} ${at + 1} of ${items.length}`, pages > 1 && `Part ${page} of ${pages}`].filter(Boolean).join(" · ");
    bar.hidden = !say;
    const from = items[at] && items[at].querySelector(".change-kind"), kind = view.querySelector("[data-one-kind]");
    if (kind.innerHTML !== (from ? from.innerHTML : "")) kind.replaceChildren(...(from ? from.cloneNode(true).childNodes : []));
    kind.className = from ? from.className : "change-kind";
    const count = bar.querySelector("[data-one-count]");
    if (count.textContent !== say) count.textContent = say;
    const set = (button, to, within, there) => {
      const words = (to < 0 ? "Previous " : "Next ") + (within || (pages > 1 && !there) ? "part" : what);
      if (button.textContent !== words) button.textContent = words;
      button.setAttribute("aria-disabled", String(!within && !there));
    };
    set(bar.querySelector(".step-back"), -1, page > 1, at > 0);
    set(bar.querySelector(".step-on"), 1, page < pages, at < items.length - 1);
  }
  function one(view, at, where = "first") {
    const items = all("[data-one]", view);
    at = Math.max(0, Math.min(items.length - 1, at));
    items.forEach((item, i) => item.classList.toggle("on", i === at));
    sides.get(view).to(where);
    row(view);
  }
  function go(view, by) {
    const steps = all(".fit-step", view), next = by < 0 ? steps[0] : steps[1];
    if (next && !off(next)) next.click();
    else one(view, all("[data-one]", view).findIndex(item => item.classList.contains("on")) + by, by < 0 ? "last" : "first");
    row(view);
  }
  function show(name) {
    press(all("[data-show]"), panel.querySelector(`[data-show="${name}"]`));
    for (const view of all("[data-view]")) view.classList.toggle("on", view.dataset.view === name);
    lay();
  }

  panel.addEventListener("click", event => {
    const on = what => event.target.closest(what);
    const tab = on("[data-exhibit-tab]"), slice = on("[data-slice]"), to = on("[data-one-step]"),
      view = on("[data-show]"), post = on("[data-find-post]");
    if (tab) {
      press(all("[data-exhibit-tab]"), tab);
      for (const x of all(".ex")) x.classList.toggle("on", x.dataset.exhibit === tab.dataset.exhibitTab);
      lay(true);
    } else if (slice) {
      const exhibit = slice.closest(".ex"), at = slice.dataset.slice;
      if (!exhibit.querySelector(`[data-said="${at}"]`)) return;
      press(all("button[data-slice]", exhibit), exhibit.querySelector(`button[data-slice="${at}"]`));
      for (const said of all("[data-said], [data-chosen]", exhibit)) said.classList.toggle("on", (said.dataset.said || said.dataset.chosen) === at);
    } else if (to && !off(to)) go(to.closest("[data-view]"), Number(to.dataset.oneStep));
    else if (view) show(view.dataset.show);
    else if (post) move(post);
    else if (on("[data-stale-show]")) reopen();
  });

  // --------------------------------------------------- off the page, or back
  async function move(button) {
    const place = button.parentNode, where = button.dataset.findPost;
    button.disabled = true;
    let said = "The page could not reach self-learn just now.";
    try {
      const answer = await fetch(where, {method: "POST", credentials: "same-origin", headers: {"HX-Request": "true"}});
      const there = answer.headers.get("HX-Redirect");
      if (answer.ok && there) { location.assign(there); return; }
      said = answer.status === 409 ? await answer.text() : "That did not work just now.";
    } catch { /* said below */ }
    const wrong = Object.assign(document.createElement("span"), {className: "find-error", textContent: said});
    wrong.setAttribute("role", "alert");
    const again = Object.assign(document.createElement("button"), {type: "button", className: "find-quiet", textContent: "Try again"});
    again.dataset.findPost = where;
    place.replaceChildren(wrong, " ", again);
    again.focus();
  }

  // --------------------------------------------- what may have changed since
  // A finding written anew at night is another one, with another question. What
  // stands here stays as they read it, all of it, and nothing they typed goes
  // out before they have seen the new one.
  const stale = panel.querySelector("[data-stale]");
  function rewritten() {
    stale.querySelector("[data-stale-words]").hidden = !box.value.trim();
    stale.hidden = false;
  }
  // Their words go along where the conversation script looks for them
  // (you-talk.js: what is typed about a finding), and only when they are there.
  let warned = false;
  function reopen() {
    const place = "self-learn.you.talk-finding-" + panel.dataset.finding;
    let kept = !box.value.trim();
    try {
      if (!kept) sessionStorage.setItem(place, box.value);
      kept = kept || sessionStorage.getItem(place) === box.value;
    } catch { /* it is full, or not allowed */ }
    if (!kept && !warned) {
      warned = true;
      stale.querySelector("[data-stale-words]").textContent = "This browser could not keep your words. Copy them before you open the finding as it is now.";
      stale.querySelector("[data-stale-show]").textContent = "I have copied them, show the finding";
      stale.focus();
      return;
    }
    location.assign("/you/findings/" + panel.dataset.finding);
  }
  function hold(event) {
    const sends = event.type === "click" ? event.target.closest("[data-talk-send], [data-talk-retry]") :
      event.target === box && event.key === "Enter" && (event.ctrlKey || event.metaKey);
    if (!sends || stale.hidden) return;
    event.preventDefault();
    event.stopPropagation();
    rewritten();
    stale.focus();
  }
  panel.addEventListener("click", hold, true);
  panel.addEventListener("keydown", hold, true);
  // The send that crossed with the rewriting is refused by the server with
  // this sentence (you_talk_routes): it is said once, and here.
  const line = panel.querySelector("[data-talk-line]");
  new MutationObserver(() => {
    if (!line.textContent.startsWith("Self-learn has rewritten this finding")) return;
    line.textContent = "";
    rewritten();
    stale.focus();
  }).observe(line, {childList: true, subtree: true, characterData: true});

  let asking = false, missed = false;
  async function renew() {
    if (asking) { missed = true; return; }
    asking = true;
    try {
      const answer = await fetch("/you/findings/" + panel.dataset.finding, {credentials: "same-origin"});
      const fresh = answer.ok && new DOMParser().parseFromString(await answer.text(), "text/html");
      const theirs = fresh && fresh.querySelector("[data-finding]");
      if (theirs && theirs.dataset.version !== panel.dataset.version) {
        if (box.value.trim() || mid.classList.contains("talking")) rewritten();
        else location.reload();
      } else if (theirs) {
        // What stands around the finding, all of it from the one answer.
        for (const part of document.querySelectorAll("[data-now]")) {
          const now = fresh.querySelector(`[data-now="${part.dataset.now}"]`);
          if (!now || now.innerHTML === drawn.get(part)) continue;
          drawn.set(part, now.innerHTML);
          part.replaceChildren(...now.childNodes);
        }
        limit();
      }
    } catch { /* what stands is still true of when it was read */ }
    asking = false;
    if (missed) { missed = false; renew(); }
  }

  // ------------------------------------------------------- the conversation
  function swapped({regions, running, draft, moved}) {
    if (regions.includes("log") && panel.querySelector('[data-talk-region="log"] .said')) {
      mid.classList.add("talking");
      lay();
    }
    const change = panel.querySelector('[data-view="change"]');
    if (regions.includes("draft")) {
      // The change they were on, if it is still there; else what is new in it.
      const cards = all("[data-one]", change);
      one(change, moved ? cards.findIndex(c => c.classList.contains("draft-fresh")) : on);
      if (moved && draft) show("change");
    }
    if (regions.includes("outcomes")) one(panel.querySelector('[data-view="effects"]'), 0);
    if (!running && regions.includes("log")) renew();
  }
  // Which change they are on, for when the draft is drawn again.
  let on = 0;
  new MutationObserver(() => {
    const at = all('[data-view="change"] [data-one]').findIndex(c => c.classList.contains("on"));
    if (at >= 0) on = at;
  }).observe(panel.querySelector('[data-view="change"]'), {subtree: true, attributes: true, attributeFilter: ["class"]});

  lay();
  new ResizeObserver(() => lay()).observe(evidence);
  sides.forEach((_fitted, view) => one(view, 0));
  talk.to("last");
  SelfLearnTalk.mount(panel, {disc: panel.dataset.disc || null, about: "finding", ref: panel.dataset.finding,
    version: Number(panel.dataset.version) || null, view: "panel", onSwap: swapped});
  document.addEventListener("self-learn:refresh", renew);
})();
