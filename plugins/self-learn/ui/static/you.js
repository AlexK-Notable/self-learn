// The pages behind the findings (templates/you_model*.html). Five small jobs:
// 1. The page is never reloaded under the person: every act answers in place,
//    so a ledger refresh broadcast is taken here.
// 2. What they type is kept (sessionStorage) until it has been sent and
//    taken, so a failed request or a refresh never loses it.
// 3. Focus is not lost when the control that had it is swapped away.
// 4. The page stays short: see keep().
// 5. What does not fit a part marked data-fit is stepped through (you-fit.js),
//    beginning where the one that is chosen stands.
// (Talking a part through has its own page: static/you-talk.js.)
(() => {
  "use strict";
  const page = document.querySelector(".you-page");
  if (!page) return;

  document.addEventListener("self-learn:refresh", event => event.preventDefault());

  // A refusal that says where it belongs is shown there. htmx shows no 409.
  document.addEventListener("htmx:beforeSwap", event => {
    const {xhr} = event.detail;
    if (!xhr || xhr.status !== 409 || !xhr.getResponseHeader("HX-Retarget")) return;
    event.detail.shouldSwap = true;
    event.detail.isError = false;
  });

  const prefix = "self-learn.you.";
  const memory = new Map();  // where the browser keeps nothing for us
  const store = {
    get(key) {
      if (memory.has(key)) return memory.get(key);
      try { return sessionStorage.getItem(prefix + key); } catch { return null; }
    },
    set(key, value) {
      memory.delete(key);
      try {
        if (value) sessionStorage.setItem(prefix + key, value);
        else sessionStorage.removeItem(prefix + key);
      } catch { memory.set(key, value || null); }
    },
  };
  // A form sends its line breaks as two characters.
  const flat = text => (text || "").replace(/\r\n?/g, "\n").trim();
  const field = key => document.querySelector(`textarea[data-draft-key="${CSS.escape(key)}"]`);
  const within = (root, selector) =>
    [...(root.matches && root.matches(selector) ? [root] : []), ...(root.querySelectorAll ? root.querySelectorAll(selector) : [])];

  // Words belong to the wording they were written under (data-draft-reads, a mark of
  // it, and data-draft-about). When the question reads differently now, or nobody
  // knows how it read, they do not go in its box: they are kept apart (".earlier")
  // and shown there with how it read, until they are taken over or let go of.
  const parsed = text => { try { return JSON.parse(text); } catch { return null; } };
  function restore(root) {
    within(root, "textarea[data-draft-key]").forEach(box => {
      const {draftKey: key, draftReads: reads} = box.dataset, words = store.get(key);
      if (words && reads) {
        const under = parsed(store.get(key + ".about"));
        if (!Array.isArray(under) || under[0] !== reads) {
          const earlier = parsed(store.get(key + ".earlier"));
          store.set(key + ".earlier", JSON.stringify([[Array.isArray(under) ? under[1] : null, words], ...(Array.isArray(earlier) ? earlier : [])]));
          store.set(key, null);
          store.set(key + ".about", null);
        } else box.value = words;
      } else if (words) box.value = words;
      if (reads) apart(key, box);
    });
  }
  function keepWords(box) {
    const {draftKey: key, draftReads: reads, draftAbout: about} = box.dataset;
    store.set(key, box.value);
    if (reads) store.set(key + ".about", box.value ? JSON.stringify([reads, about]) : null);
  }
  function apart(key, box) {
    const place = document.querySelector(`[data-kept="${CSS.escape(key)}"]`);
    if (!place) return;
    const all = parsed(store.get(key + ".earlier")), first = Array.isArray(all) ? all[0] : null;
    place.hidden = !first;
    if (!first) return;
    const [about, words] = first;
    place.querySelector("[data-kept-why]").textContent = about
      ? "You wrote these words when the question read: “" + about + "”" : "You wrote these words when the question may have read differently.";
    place.querySelector("[data-kept-words]").textContent = words;
    const done = () => {
      store.set(key + ".earlier", all.length > 1 ? JSON.stringify(all.slice(1)) : null);
      apart(key, box);
      box.focus();
    };
    place.querySelector("[data-kept-drop]").onclick = done;
    place.querySelector("[data-kept-use]").onclick = () => {
      box.value = box.value.trim() ? box.value.trimEnd() + "\n\n" + words : words;
      keepWords(box);
      done();
    };
  }

  // An element marked data-draft-done says that the words in data-draft-was
  // were taken: only those are done with. What they have written since stays,
  // and moves to data-draft-to when the act made another conclusion.
  function taken(root) {
    within(root, "[data-draft-done]").forEach(mark => {
      const {draftDone: key, draftWas: was, draftTo: to} = mark.dataset;
      mark.removeAttribute("data-draft-done");
      const box = field(key), now = store.get(key);
      if (now !== null && flat(now) !== flat(was)) {
        if (to && to !== key) { store.set(to, now); store.set(key, null); }
        return;
      }
      store.set(key, null);
      store.set(key + ".about", null);
      if (box && flat(box.value) === flat(was)) box.value = "";
    });
  }

  document.addEventListener("input", event => {
    const box = event.target;
    if (!box.matches || !box.matches("textarea[data-draft-key]")) return;
    keepWords(box);
  });
  document.addEventListener("htmx:load", event => { taken(event.detail.elt); restore(event.detail.elt); step(event.detail.elt); });
  restore(page);

  // Heights are set only where there is something to step with (you-model.css).
  const steps = window.SelfLearnFit;
  if (steps) page.classList.add("steps");
  const stepped = new WeakSet();
  function step(root) {
    if (!steps) return;
    within(root, "[data-fit]").forEach(part => {
      if (stepped.has(part)) return;
      stepped.add(part);
      // "Earlier" and "Later" are a conversation's words. As on the findings page, a list
      // to choose from (data-fit-choose) has "Previous" and "Next"; evidence and text, their parts.
      // The bar also says which list it steps through and which of its rows are in sight.
      const words = "fitChoose" in part.dataset ? ["Previous", "Next"] : ["Previous part", "Next part"];
      const list = part.dataset.fitName, items = [...part.querySelectorAll("[data-fit-whole]")];
      const name = () => {
        const bar = part.querySelector(":scope > .fit-bar");
        if (!bar) return;
        bar.querySelectorAll(".fit-step").forEach((button, i) => {
          if (button.textContent !== words[i]) button.textContent = words[i];
        });
        if (!list) return;
        if (bar.getAttribute("aria-label") !== list) bar.setAttribute("aria-label", list);
        let range = bar.querySelector(".fit-range");
        if (!range) {
          range = document.createElement("span");
          range.className = "fit-range";
          bar.append(range);
        }
        const seen = items.map((item, i) => item.getClientRects().length ? i + 1 : 0).filter(Boolean);
        const from = seen[0], to = seen.at(-1);
        const inSight = seen.length ? `${list}: ${from === to ? from : from + " to " + to} of ${items.length}` : "";
        if (range.textContent !== inSight) range.textContent = inSight;
      };
      // The chosen one is stepped to, also when the part is fitted anew, until they step themselves.
      const here = part.querySelector("[data-here], [aria-current]");
      let theirs = !here;
      part.addEventListener("click", event => { if (event.isTrusted && event.target.closest(".fit-step")) theirs = true; }, true);
      const seek = () => {
        const later = part.querySelector(":scope > .fit-bar > .fit-step:nth-of-type(2)");
        while (!theirs && later && !here.getClientRects().length && later.getAttribute("aria-disabled") !== "true") later.click();
      };
      new MutationObserver(() => { seek(); name(); }).observe(part, {childList: true, subtree: true, characterData: true});
      steps.fit(part);
      seek();
      name();
    });
  }
  step(page);

  // No page is taller than a screen and a half on a wide screen, whatever an act
  // has said on it and however much stands in a box: the parts that step give way
  // (--over, then --over-2, then .tight, you-model.css) and are fitted again by themselves.
  const MOST = 1350;
  const wide = matchMedia("(min-width: 961px)");
  function keep() {
    const names = ["--over", "--over-2"];
    names.forEach(name => page.style.removeProperty(name));
    page.classList.remove("tight");
    const pie = page.querySelector(".one-pie");
    const beside = () => pie && page.style.setProperty("--beside", pie.offsetHeight + "px");
    page.style.removeProperty("--beside");
    if (!steps || !wide.matches) return;
    beside();
    for (const name of names) {
      const over = document.documentElement.scrollHeight - MOST;
      if (over <= 0) return;
      page.style.setProperty(name, over + "px");
    }
    page.classList.toggle("tight", document.documentElement.scrollHeight > MOST);
    beside();
  }
  if (page.classList.contains("model-page")) {
    new ResizeObserver(keep).observe(page);
    keep();
  }

  // Focus: when the button that had it was swapped away, move it to what
  // the swap said; never take it from somewhere the person still is.
  document.addEventListener("htmx:afterSettle", () => {
    const fresh = page.querySelector("[data-you-focus]:not([data-you-focused])");
    if (!fresh) return;
    fresh.setAttribute("data-you-focused", "");
    const active = document.activeElement;
    if (!active || active === document.body || !document.contains(active)) fresh.focus();
  });
})();
