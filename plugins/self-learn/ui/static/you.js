// The "You" page (templates/you.html). Five small jobs:
// 1. The page is never reloaded under the person: every act updates its
//    belief in place, so a ledger refresh broadcast is taken here.
// 2. What they type is kept (sessionStorage) until it has been sent and
//    taken, so a failed request or a refresh never loses it.
// 3. Focus is not lost when the control that had it is swapped away.
// 4. "Ask it about this" points the question box at one belief.
// 5. The overview beside the page marks the part being read.
(() => {
  "use strict";
  const page = document.querySelector(".you-page");
  if (!page) return;

  document.addEventListener("self-learn:refresh", event => event.preventDefault());

  const prefix = "self-learn.you.";
  const store = {
    get(key) {
      try { return sessionStorage.getItem(prefix + key); } catch { return null; }
    },
    set(key, value) {
      try {
        if (value) sessionStorage.setItem(prefix + key, value);
        else sessionStorage.removeItem(prefix + key);
      } catch { /* the field still holds the text */ }
    },
  };
  const field = key => document.querySelector(`textarea[data-draft-key="${CSS.escape(key)}"]`);
  const within = (root, selector) =>
    [...(root.matches && root.matches(selector) ? [root] : []), ...(root.querySelectorAll ? root.querySelectorAll(selector) : [])];

  function restore(root) {
    within(root, "textarea[data-draft-key]").forEach(box => {
      const kept = store.get(box.dataset.draftKey);
      if (!kept || kept === box.value) return;
      box.value = kept;
      let fold = box.closest("details");
      while (fold) { fold.open = true; fold = fold.parentElement.closest("details"); }
    });
  }

  // An element marked data-draft-done says its text was taken. With
  // data-draft-was, the box is emptied only if it still holds that text
  // (the person may have started on something new meanwhile).
  function taken(root) {
    within(root, "[data-draft-done]").forEach(mark => {
      const key = mark.dataset.draftDone;
      const was = mark.dataset.draftWas;
      mark.removeAttribute("data-draft-done");
      const box = field(key);
      if (was === undefined) { store.set(key, null); return; }
      if (box && box.value.trim() !== was.trim()) return;
      store.set(key, null);
      if (box) box.value = "";
      if (key === "talk") pointAt(null, null);
    });
  }

  document.addEventListener("input", event => {
    const box = event.target;
    if (box.matches && box.matches("textarea[data-draft-key]")) store.set(box.dataset.draftKey, box.value);
  });
  document.addEventListener("htmx:load", event => { taken(event.detail.elt); restore(event.detail.elt); });
  restore(page);

  // Focus: when the button that had it was swapped away, move it to what
  // the swap said; never take it from somewhere the person still is.
  document.addEventListener("htmx:afterSettle", () => {
    const fresh = page.querySelector("[data-you-focus]:not([data-you-focused])");
    if (!fresh) return;
    fresh.setAttribute("data-you-focused", "");
    const active = document.activeElement;
    if (!active || active === document.body || !document.contains(active)) fresh.focus();
  });

  // Opening "Not quite" or "Say something about this" puts the cursor in its box.
  page.addEventListener("toggle", event => {
    const fold = event.target;
    if (!fold.open || !fold.matches(".belief-reword, .unsure-say")) return;
    const box = fold.querySelector("textarea");
    if (box) { box.focus(); box.setSelectionRange(box.value.length, box.value.length); }
  }, true);

  const about = page.querySelector("[data-talk-about]");
  const talk = document.getElementById("you-talk-text");
  function pointAt(id, title) {
    if (!about) return;
    about.querySelector("[data-talk-about-id]").value = id || "";
    about.querySelector("[data-talk-about-title]").textContent = title || "";
    about.hidden = !id;
  }
  page.addEventListener("click", event => {
    const ask = event.target.closest("[data-ask-about]");
    if (ask && talk) {
      pointAt(ask.dataset.askAbout, ask.dataset.askTitle);
      talk.scrollIntoView({block: "center"});
      talk.focus();
      return;
    }
    if (event.target.closest("[data-talk-about-clear]")) {
      pointAt(null, null);
      if (talk) talk.focus();
    }
  });

  // A link to a belief opens it.
  function openTarget() {
    let id = "";
    try { id = decodeURIComponent(location.hash.slice(1)); } catch { return; }
    const target = id && document.getElementById(id);
    const fold = target && target.querySelector(":scope > details.belief-open");
    if (fold) fold.open = true;
    const outer = target && target.closest("details");
    if (outer) outer.open = true;
  }
  window.addEventListener("hashchange", openTarget);
  openTarget();

  // The overview marks the part of the page being read: the last part
  // whose heading has passed near the top of the window.
  const marks = [...page.querySelectorAll(".you-toc a[data-toc]")]
    .map(link => {
      let id = "";
      try { id = decodeURIComponent(link.getAttribute("href").slice(1)); } catch { /* skip */ }
      return {link, target: id && document.getElementById(id)};
    })
    .filter(mark => mark.target);
  let pending = false;
  function mark() {
    pending = false;
    const line = Math.min(120, window.innerHeight / 3);
    let here = null;
    for (const m of marks) {
      if (m.target.getBoundingClientRect().top <= line) here = m;
    }
    if (!here && marks.length) here = marks[0];
    // At the very end, the last part on screen is the one being read.
    if (window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2) {
      for (const m of marks) {
        if (m.target.getBoundingClientRect().top < window.innerHeight) here = m;
      }
    }
    marks.forEach(m => {
      if (m === here) m.link.setAttribute("aria-current", "location");
      else m.link.removeAttribute("aria-current");
    });
  }
  if (marks.length) {
    window.addEventListener("scroll", () => {
      if (!pending) { pending = true; requestAnimationFrame(mark); }
    }, {passive: true});
    mark();
  }
})();
