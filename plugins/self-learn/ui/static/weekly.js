(() => {
  const rail = document.querySelector(".week-rail");
  if (rail) {
    const measure = () => rail.toggleAttribute("data-fits",
      innerWidth > 720 && rail.offsetHeight + 32 <= innerHeight);
    new ResizeObserver(measure).observe(rail);
    window.addEventListener("resize", measure);
  }

  async function loadDisclosure(details, force = false) {
    if (!details.open || details.dataset.loading || (!force && details.dataset.loaded)) return;
    const target = details.querySelector("[data-week-target]");
    details.dataset.loading = "true";
    target.setAttribute("aria-busy", "true");
    try {
      const response = await fetch(details.dataset.weekLoad);
      const html = await response.text();
      if (!response.ok) {
        const error = new DOMParser().parseFromString(html, "text/html").querySelector("[role=alert]");
        if (error) target.replaceChildren(error);
        throw Error();
      }
      target.innerHTML = html;
      htmx.process(target);
      details.dataset.loaded = "true";
    } catch {
      const retry = document.createElement("button");
      retry.type = "button";
      retry.textContent = "Could not read this section. Try again";
      retry.addEventListener("click", () => loadDisclosure(details, true));
      target.querySelector("button")?.remove();
      target.prepend(retry);
    } finally {
      delete details.dataset.loading;
      target.removeAttribute("aria-busy");
    }
  }
  document.querySelectorAll("details[data-week-load]").forEach(details =>
    details.addEventListener("toggle", () => loadDisclosure(details)));
  const ask = document.querySelector("#ask-report details");
  ask?.addEventListener("click", event => {
    const chip = event.target.closest("[data-ask-chip]");
    const box = ask.querySelector("[data-ask-box]");
    if (chip && !chip.disabled && box && !box.disabled) {
      box.value = chip.textContent.trim();
      box.form.requestSubmit();
    }
  });
  function openTarget() {
    const target = document.getElementById(decodeHash());
    if (target?.matches("details")) target.open = true;
    if (target?.id === "ask-report") ask.open = true;
  }
  function decodeHash() {
    try { return decodeURIComponent(location.hash.slice(1)); } catch { return ""; }
  }
  window.addEventListener("hashchange", openTarget);
  openTarget();

  const reader = document.querySelector("[data-week-reader]");
  if (!reader) return;
  // Keep other drafts and armed confirmations in place when a receipt arrives.
  // Read the dated document so another publication cannot change this count.
  let sequence = 0;
  async function updateStatus() {
    const ticket = ++sequence;
    const status = reader.querySelector("[data-week-count]");
    try {
      const response = await fetch(reader.dataset.weekReader);
      if (!response.ok) throw Error();
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      const count = page.querySelector("[data-week-count]");
      if (!count) throw Error();
      if (sequence !== ticket) return;
      status.textContent = count.textContent;
      for (const widget of reader.querySelectorAll("[data-question-answer]")) {
        const next = page.getElementById(widget.id);
        if (!next || next.parentElement.id !== widget.parentElement.id ||
            widget.matches("[data-editing]") || widget.querySelector("[data-receipt]") || widget.contains(document.activeElement) ||
            widget.querySelector(".htmx-request, input:checked") ||
            widget.querySelector("textarea")?.value || widget.innerHTML === next.innerHTML) continue;
        widget.replaceWith(next);
        htmx.process(next);
      }
    } catch {
      if (sequence === ticket) status.textContent = "Questions · refresh unavailable";
    }
  }
  let timer;
  function scheduleStatus() {
    clearTimeout(timer);
    timer = setTimeout(updateStatus, 150);
  }
  document.addEventListener("self-learn:refresh", event => {
    if (!reader.querySelector("[data-editing], [data-receipt], .htmx-request, details[open]") &&
        !reader.contains(document.activeElement)) return;
    event.preventDefault();
    scheduleStatus();
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) scheduleStatus(); });
  document.addEventListener("htmx:afterRequest", event => {
    const path = event.detail.requestConfig?.path || "";
    if (path.endsWith("/answer") && event.detail.successful) {
      scheduleStatus();
      htmx.ajax("GET", "/inbox/count", {target: "#nav-inbox", swap: "innerHTML"});
    }
  });
  document.addEventListener("htmx:beforeSwap", event => {
    if (event.detail.target?.closest("[data-week-chat]") && event.detail.xhr.status >= 400) {
      event.detail.target = document.querySelector("#ws-ask-status");
      event.detail.shouldSwap = true;
    }
  });
  document.addEventListener("self-learn:sse", event => {
    const msg = event.detail;
    const chat = ask?.querySelector("[data-week-chat]");
    if (msg.type !== "ask" || !chat || msg.item !== chat.dataset.weekChat) return;
    const live = chat.querySelector("[data-live-text]");
    if (msg.ev === "delta" && live) live.textContent += msg.text || "";
    if (msg.ev === "start" || msg.ev === "end") {
      const running = msg.ev === "start";
      chat.querySelector("[data-ask-stop]").hidden = !running;
      chat.querySelector("[data-ask-send]").disabled = running || !!chat.querySelector("[data-ask-off]");
      if (!running) {
        delete ask.dataset.loaded;
        if (!chat.dataset.failed) loadDisclosure(ask, true);
      } else {
        delete chat.dataset.failed;
      }
    }
    if (msg.ev === "error") {
      chat.dataset.failed = "true";
      chat.querySelector("#ws-ask-status").textContent = msg.message || "The agent could not answer.";
    }
  });
})();
