// Links kept from when everything about the person was on one page, /you and later
// /you/model. The part after "#" never reaches the server, so it is passed on here
// (templates/partials/you_forward.html, you_links.py).
(() => {
  "use strict";
  const {model, parts} = document.currentScript.dataset;
  const known = JSON.parse(parts);
  function pass() {
    let was = "";
    try { was = decodeURIComponent(location.hash.slice(1)); } catch { return; }
    const belief = /^belief-(um-[0-9a-z]{4,32})$/.exec(was);
    const to = belief ? model + "/" + belief[1] : /^noticed-\d{1,3}$/.test(was) ? model + "?open=" + was
      : Object.hasOwn(known, was) ? known[was] : null;
    // Already there: the page they are on is the one the link means.
    if (to && to.split("#")[0] !== location.pathname + location.search) location.replace(to);
  }
  addEventListener("hashchange", pass);
  pass();
})();
