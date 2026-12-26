// Links kept from when everything about the person was on /you. The part after
// "#" never reaches the server, so it is passed on here
// (templates/partials/you_forward.html, you_links.py).
(() => {
  "use strict";
  const {model, parts} = document.currentScript.dataset;
  let was = "";
  try { was = decodeURIComponent(location.hash.slice(1)); } catch { return; }
  const belief = /^belief-(um-[0-9a-z]{4,32})$/.exec(was);
  const known = JSON.parse(parts);
  if (belief) location.replace(model + "/" + belief[1]);
  else if (Object.hasOwn(known, was)) location.replace(model + "/" + known[was]);
  else if (/^(how-you-decide|noticed(-\d+)?)$/.test(was)) location.replace(model + "#" + was);
})();
