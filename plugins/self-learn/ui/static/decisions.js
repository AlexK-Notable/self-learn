"use strict";

document.addEventListener("htmx:load", function (event) {
  event.target.querySelectorAll("[data-decision-seen]").forEach(button => { button.disabled = false; });
});

document.addEventListener("change", function (event) {
  const select = event.target.closest("#decision-kind");
  if (!select) return;
  const url = new URL(select.form.action);
  url.search = new URLSearchParams(new FormData(select.form));
  window.location.assign(url);
});

document.addEventListener("htmx:afterSettle", function (event) {
  const source = event.detail.requestConfig?.elt;
  const swapped = event.detail.elt;
  if (source?.matches("[data-night-paging]")) {
    swapped.querySelector("[data-group-heading]")?.focus();
  }
  if (swapped.id === "decisions" && swapped.querySelector("[data-verb-success]")) {
    const badge = document.querySelector("#nav-inbox [data-inbox-link]");
    if (badge) {
      badge.setAttribute("data-background-read", "");
      htmx.ajax("GET", "/inbox/count", {source: badge, target: badge, swap: "outerHTML"});
    }
  }
});
