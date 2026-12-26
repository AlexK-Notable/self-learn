// A conversation's own page (templates/you_talk.html): mounts it, and keeps what
// it is about in sight.
(() => {
  "use strict";
  const page = document.querySelector(".talk-page[data-talk]");
  if (!page) return;
  const {talk: disc, about, ref} = page.dataset;

  // Opened from the box on the model's page with words: they were sent, or
  // they wait here in the box.
  let words = null;
  if (new URLSearchParams(location.search).get("from") === "box") {
    try {
      words = sessionStorage.getItem("self-learn.you.talk");
      sessionStorage.removeItem("self-learn.you.talk");
    } catch { /* they are still in the box they were typed in */ }
    history.replaceState(null, "", location.pathname + location.hash);
  }
  SelfLearnTalk.mount(page, {disc, about, ref: ref || null, words});

  // What it is about stays in sight once its heading has scrolled away.
  const pin = page.querySelector("[data-talk-pin]");
  const heading = page.querySelector(".talk-about");
  if (pin && heading && "IntersectionObserver" in window) {
    new IntersectionObserver(seen => { pin.hidden = seen[0].isIntersecting; }).observe(heading);
  }
})();
