// Apply the saved preference before first paint. System mode follows CSS media
// changes directly, including while storage is blocked or a tab is already open.
(function () {
  "use strict";
  const key = "self-learn.theme";
  function apply(value) {
    const root = document.documentElement;
    if (value === "dark" || value === "light") root.dataset.theme = value;
    else delete root.dataset.theme;
    const select = document.getElementById("site-theme");
    if (select) select.value = root.dataset.theme || "system";
  }
  try { apply(localStorage.getItem(key)); } catch { apply(null); }
  document.addEventListener("DOMContentLoaded", () => {
    const select = document.getElementById("site-theme");
    if (!select) return;
    select.value = document.documentElement.dataset.theme || "system";
    select.parentElement.hidden = false;
    select.addEventListener("keydown", event => event.stopPropagation());
    select.addEventListener("change", () => {
      apply(select.value);
      try {
        if (select.value === "system") localStorage.removeItem(key);
        else localStorage.setItem(key, select.value);
      } catch { /* The selection still holds for this document. */ }
    });
  });
  window.addEventListener("storage", event => {
    if (event.key === key || event.key === null) apply(event.newValue);
  });
})();
