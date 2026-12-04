"use strict";

{
  const weekSection = () => document.getElementById("nights");
  const number = () => weekSection()?.dataset.week || "0";
  const ruleList = () => document.getElementById("health-rules-list");
  const weekSwaps = new WeakMap();

  function syncLinks() {
    const list = ruleList();
    if (!list) return;
    document.querySelectorAll("[data-week-link]").forEach(link => {
      const url = new URL(link.href);
      for (const key of ["q", "all"]) {
        if (list.dataset[key]) url.searchParams.set(key, list.dataset[key]);
        else url.searchParams.delete(key);
      }
      link.href = url.pathname + url.search + url.hash;
    });
    list.querySelectorAll("[data-health-clear], [data-health-all]").forEach(link => {
      const url = new URL(link.href);
      if (number() !== "0") url.searchParams.set("week", number());
      else url.searchParams.delete("week");
      link.href = url.pathname + url.search;
    });
  }

  document.addEventListener("htmx:configRequest", event => {
    const {elt, parameters} = event.detail;
    if (elt.matches("[data-week-link]")) {
      const url = new URL(elt.href);
      url.searchParams.forEach((value, key) => { parameters[key] = value; });
    } else if (elt.matches(".health-filter") && number() !== "0") {
      parameters.week = number();
    }
  });

  document.addEventListener("htmx:beforeSwap", event => {
    const {target, xhr} = event.detail;
    if (target?.id !== "nights") return;
    const active = document.activeElement;
    weekSwaps.set(xhr, {
      focus: target.contains(active) && active.matches("[data-week-link]") ? active.id : "",
      countsOpen: Boolean(target.querySelector(".chart-table[open]")),
    });
  });

  document.addEventListener("htmx:afterSwap", event => {
    const elt = event.detail.elt;
    if (elt.id === "nights") {
      const counts = elt.querySelector(".chart-table");
      if (weekSwaps.get(event.detail.xhr)?.countsOpen && counts) counts.open = true;
    }
    if (["nights", "health-rules-list", "health-body"].includes(elt.id)) syncLinks();
    // The browser may have looked for the hash before the lazy section arrived.
    if (elt.id === "health-body" && /^#[\w-]+$/.test(location.hash)) {
      const anchor = document.getElementById(location.hash.slice(1));
      anchor?.scrollIntoView();
      if (anchor?.id === "nights"
          && [document.body, document.getElementById("self-learn-ui-content")].includes(document.activeElement)) {
        document.getElementById("health-week-heading").focus({preventScroll: true});
      }
    }
  });

  document.addEventListener("htmx:afterSettle", event => {
    if (event.detail.elt.id !== "nights") return;
    const previous = weekSwaps.get(event.detail.xhr)?.focus;
    if (previous && !document.getElementById(previous)
        && [document.body, weekSection()].includes(document.activeElement)) {
      document.getElementById("health-week-heading").focus({preventScroll: true});
    }
  });

  for (const name of ["htmx:responseError", "htmx:sendError", "htmx:timeout"]) {
    document.addEventListener(name, event => {
      const target = event.detail.target;
      if (target?.id === "nights") target.querySelector(".health-week-error").hidden = false;
    });
  }

  document.addEventListener("click", event => {
    const link = event.target.closest("[data-health-disclose]");
    if (link) document.getElementById(link.hash.slice(1)).open = true;
  });
}
