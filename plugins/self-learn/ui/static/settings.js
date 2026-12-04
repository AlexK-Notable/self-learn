/* A Settings draft lives in its row. Every write uses the existing row POST. */
(() => {
  "use strict";

  const search = document.querySelector("[data-settings-find]");
  if (!search) return;
  const searchForm = search.form;
  const clear = document.querySelector("[data-settings-clear]");
  const status = document.querySelector("[data-settings-status]");
  const none = document.querySelector("[data-settings-none]");
  const groups = Array.from(document.querySelectorAll("[data-settings-group]"));
  const links = Array.from(document.querySelectorAll("[data-settings-chip]"));
  const formSelector = "form[data-setting-form]";
  const field = form => form.elements.value;
  const release = () => document.dispatchEvent(new CustomEvent("self-learn:release-reload"));
  let selected = searchForm.elements.group.value;
  let busy = false;

  function updateView() {
    const query = search.value.trim();
    const terms = query.toLowerCase().split(/\s+/).filter(Boolean);
    let shown = 0;
    for (const group of groups) {
      const id = group.dataset.settingsGroup;
      const link = links.find(link => link.dataset.settingsChip === id);
      if (id === selected) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
      const rows = Array.from(group.querySelectorAll(".setting"));
      const matches = rows.filter(row => terms.every(term => row.dataset.find.includes(term)));
      for (const row of rows) row.hidden = !matches.includes(row);
      group.hidden = query ? matches.length === 0 : id !== selected;
      shown += matches.length;
      const count = group.querySelector("[data-settings-count]");
      const size = query && matches.length < rows.length ? matches.length + " of " + rows.length : rows.length;
      count.textContent = size + (rows.length === 1 ? " setting" : " settings");
      const classes = group.querySelector("[data-settings-classes]");
      if (classes) classes.hidden = !classes.querySelector(".setting:not([hidden])");
      const actions = group.querySelector("[data-group-actions]");
      if (actions) actions.hidden = Boolean(query);
    }
    searchForm.elements.group.value = selected;
    clear.href = "/settings?group=" + selected;
    clear.hidden = !query;
    none.hidden = !(query && shown === 0);
    status.textContent = query ? shown + (shown === 1 ? " setting matches" : " settings match") + " “" + query + "”." : "";
  }

  function showLocation() {
    const url = new URL(location.href);
    const target = url.searchParams.get("group") || url.hash.slice(1).replace(/^group-/, "");
    selected = groups.some(group => group.dataset.settingsGroup === target)
      ? target : groups[0].dataset.settingsGroup;
    search.value = url.searchParams.get("q") || "";
    updateView();
  }

  function showSearch() {
    const url = new URL(location.href);
    if (search.value.trim()) url.searchParams.set("q", search.value.trim());
    else url.searchParams.delete("q");
    history.replaceState(null, "", url);
    updateView();
  }

  function initialValue(input) {
    if (input instanceof HTMLSelectElement) {
      return (Array.from(input.options).find(option => option.defaultSelected) || input.options[0]).value;
    }
    return input.defaultValue;
  }

  function matchesCurrent(input, draft) {
    if (draft === initialValue(input)) return true;
    if (input.type !== "number" || !draft || !Number.isFinite(input.valueAsNumber)) return false;
    if (input.step === "1" && !Number.isSafeInteger(input.valueAsNumber)) return false;
    return Number(draft) === input.valueAsNumber;
  }

  function markDraft(form) {
    const active = field(form);
    form.toggleAttribute("data-setting-dirty", active.value !== initialValue(active) || active.validity.badInput);
  }

  function updateControls() {
    for (const form of document.querySelectorAll(formSelector)) {
      const row = form.closest(".setting");
      const save = form.querySelector("[data-setting-save]");
      const blocked = Boolean(row.dataset.readback);
      save.hidden = !form.hasAttribute("data-setting-dirty");
      save.disabled = busy || blocked;
      field(form).disabled = busy || row.dataset.readback === "uncertain";
    }
    for (const group of groups) {
      const save = group.querySelector("[data-group-save]");
      if (save) save.disabled = busy || Boolean(group.querySelector("[data-readback]"))
        || !group.querySelector("form[data-setting-dirty]");
    }
    for (const button of document.querySelectorAll("[data-setting-readback]")) button.disabled = busy;
  }

  function clearFeedback(row) {
    const box = row.querySelector("[data-setting-feedback]");
    box.hidden = true;
    box.removeAttribute("data-verb-error");
  }

  function feedback(row, message, readback = "") {
    const box = row.querySelector("[data-setting-feedback]");
    box.querySelector("p").textContent = message;
    box.querySelector("button").hidden = !readback;
    box.toggleAttribute("data-verb-error", Boolean(readback));
    box.hidden = false;
    if (readback) row.dataset.readback = readback;
  }

  function parseRow(html, row) {
    const next = new DOMParser().parseFromString(html, "text/html").getElementById(row.id);
    if (!next?.matches(".setting")) throw new Error("Missing setting row");
    return next;
  }

  function installRow(row, next, draft) {
    const details = next.querySelector(".setting-more");
    details.open = row.querySelector(".setting-more").open;
    row.replaceWith(next);
    const form = next.querySelector(formSelector);
    if (form && draft !== undefined) field(form).value = draft;
    if (form) markDraft(form);
    return next;
  }

  async function readRow(row, name) {
    const query = new URLSearchParams({setting: name});
    const response = await fetch("/settings?" + query, {cache: "no-store"});
    if (!response.ok) throw new Error("Setting read failed");
    return parseRow(await response.text(), row);
  }

  function showReceipt(row, receipt) {
    row.querySelector("[data-setting-feedback]").before(receipt);
    if (!row.dataset.settingSource.startsWith("config:")) {
      receipt.querySelector("p").textContent = "Saved to config.yaml. The source shown still supplies the effective value.";
    }
  }

  async function saveRow({row, name, value}) {
    let reply;
    try {
      const response = await fetch("/settings/set", {
        method: "POST",
        headers: {"HX-Request": "true"},
        body: new URLSearchParams({name, value}),
      });
      const body = await response.text();
      if ([400, 403, 404, 422, 503].includes(response.status)) {
        feedback(row, response.status === 403 ? "Reopen Settings from the launcher to save." : body);
        return false;
      }
      if (!response.ok) throw new Error("Save outcome unavailable");
      reply = parseRow(body, row);
      const refusal = reply.querySelector("[data-setting-error]")?.textContent.trim();
      if (refusal) {
        // The legacy fragment uses a generic error for missing CLI evidence.
        if (refusal === "self-learn config set " + name + " failed"
            || refusal.startsWith("self-learn-ui: verb exceeded")) throw new Error("Save outcome unavailable");
        installRow(row, reply, value);
        return false;
      }
      if (!reply.querySelector("[data-verb-success]")) throw new Error("Missing save receipt");
    } catch {
      feedback(row, "The save outcome is unknown. Check the current value before retrying.", "uncertain");
      return false;
    }

    const receipt = reply.querySelector("[data-setting-message]");
    try {
      const fresh = await readRow(row, name);
      installRow(row, fresh);
      showReceipt(fresh, receipt);
      return true;
    } catch {
      installRow(row, reply);
      feedback(reply, "Saved. The effective value could not be refreshed.", "saved");
      return true;
    }
  }

  async function checkRow(row) {
    const form = row.querySelector(formSelector);
    const draft = field(form).value;
    const acknowledged = row.dataset.readback === "saved";
    const name = form.elements.name.value;
    try {
      const fresh = await readRow(row, name);
      const freshForm = fresh.querySelector(formSelector);
      const needDraft = !acknowledged && freshForm && !matchesCurrent(field(freshForm), draft);
      const receipt = row.querySelector("[data-verb-success]")?.closest("[data-setting-message]");
      installRow(row, fresh, needDraft ? draft : undefined);
      if (receipt) showReceipt(fresh, receipt);
      if (!acknowledged) {
        feedback(fresh, !freshForm ? "Current value checked. This setting is now terminal only."
          : needDraft ? "Current value checked. Review your edit before saving again."
          : "The current value matches your edit.");
      }
    } catch {
      feedback(row, "The current value could not be checked. Try again.", row.dataset.readback);
    }
  }

  async function run(action, restoreFocus) {
    busy = true;
    searchForm.setAttribute("data-setting-dirty", "");
    updateControls();
    try {
      await action();
      updateView();
    } finally {
      busy = false;
      searchForm.removeAttribute("data-setting-dirty");
      updateControls();
      if (document.activeElement === document.body) restoreFocus()?.focus();
      release();
    }
  }

  async function saveForms(forms, groupStatus) {
    const jobs = forms.map(form => ({
      row: form.closest(".setting"), name: form.elements.name.value, value: field(form).value,
    }));
    if (!jobs.length || forms.some(form => !form.reportValidity())) return;
    await run(async () => {
      let saved = 0;
      let attempted = 0;
      for (const job of jobs) {
        attempted += 1;
        if (groupStatus) groupStatus.textContent = "Saving " + attempted + " of " + jobs.length + "…";
        if (!await saveRow(job)) break;
        saved += 1;
      }
      if (groupStatus) {
        const remaining = jobs.length - attempted;
        groupStatus.textContent = "Saved " + saved + " of " + jobs.length + "."
          + (remaining ? " " + remaining + " not attempted." : "");
      }
    }, () => {
      if (groupStatus) return groupStatus;
      const row = document.getElementById(jobs[0].row.id);
      return row.querySelector("[data-setting-feedback]:not([hidden]) button:not([hidden]), [name=value]:not(:disabled), [data-setting-dismiss]");
    });
  }

  window.addEventListener("popstate", showLocation);
  window.addEventListener("hashchange", showLocation);
  search.addEventListener("input", showSearch);
  searchForm.addEventListener("submit", event => {
    event.preventDefault();
    showSearch();
  });

  document.addEventListener("submit", event => {
    const form = event.target.closest(formSelector);
    if (!form) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (!busy && form.hasAttribute("data-setting-dirty") && !form.closest(".setting").dataset.readback) {
      void saveForms([form]);
    }
  }, true);

  function edit(event) {
    const form = event.target.closest(formSelector);
    if (!form || event.target !== field(form)) return;
    const row = form.closest(".setting");
    row.querySelector("[data-setting-message]")?.remove();
    if (!row.dataset.readback) clearFeedback(row);
    markDraft(form);
    updateControls();
    release();
  }
  document.addEventListener("input", edit);
  document.addEventListener("change", edit);

  document.addEventListener("click", event => {
    const link = event.target.closest("[data-settings-chip], [data-settings-clear]");
    if (link && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
      event.preventDefault();
      if (link === clear) {
        search.value = "";
        showSearch();
        search.focus();
      } else {
        history.pushState(null, "", link.href);
        showLocation();
      }
    }
    const save = event.target.closest("[data-group-save]");
    if (save && !busy && !save.disabled) {
      const group = save.closest("[data-settings-group]");
      const forms = Array.from(group.querySelectorAll("form[data-setting-dirty]"));
      void saveForms(forms, group.querySelector("[data-group-status]"));
    }
    const check = event.target.closest("[data-setting-readback]");
    if (check && !busy) {
      const row = check.closest(".setting");
      void run(() => checkRow(row), () => document.getElementById(row.id).querySelector(
        "[data-setting-feedback]:not([hidden]) button:not([hidden]), [name=value]"));
    }
    const dismiss = event.target.closest("[data-setting-dismiss]");
    if (dismiss) {
      const row = dismiss.closest(".setting");
      dismiss.closest("[data-setting-message]").remove();
      row.querySelector("[name=value]")?.focus();
      release();
    }
  });

  showLocation();
  updateControls();
})();
