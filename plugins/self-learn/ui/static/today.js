document.addEventListener("click", (event) => {
  const button = event.target.closest?.("[data-today-retry]");
  if (!button || !window.htmx) return;
  const section = document.getElementById(button.dataset.todayRetry);
  if (section) window.htmx.trigger(section, "retry-lazy");
});

// The shared list shortcuts receive bubbled key events. Let the browser
// activate a focused Today control before those shortcuts can claim Enter.
document.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.ctrlKey || event.altKey || event.metaKey) return;
  const control = event.target.closest?.("a[href], button, summary");
  if (control?.closest(".today-grid, #place-directory, #jobs")) {
    event.stopPropagation();
  }
}, {capture: true});

// Reserve only while visible. A new document has its own lease owner, even
// when a browser duplicates a tab. Leave a lost or unpainted claim to expire.
(() => {
  let client;
  const running = new WeakSet();
  const paint = () => new Promise(resolve => requestAnimationFrame(resolve));
  async function post(operation, key) {
    const response = await fetch("/today/answer-notice/" + operation, {
      method: "POST", headers: {"HX-Request": "true"},
      body: new URLSearchParams({key, client}),
    });
    if (!response.ok) throw new Error("Notice delivery unavailable");
    return response.json();
  }
  function inView(node) {
    const rect = node.parentElement.getBoundingClientRect();
    return rect.top < window.innerHeight && rect.bottom > 0;
  }
  async function present(node) {
    if (document.hidden || !node.isConnected || !inView(node) || running.has(node)) return;
    running.add(node);
    client ??= crypto.randomUUID();
    const key = node.dataset.answerNotice;
    let retry = 0;
    try {
      const start = performance.now();
      const claim = await post("claim", key);
      if (claim.state === "busy") retry = claim.retry_seconds;
      if (claim.state !== "claimed" || document.hidden || !node.isConnected) return;
      const use = claim.notice;
      const expires = start + claim.lease_seconds * 1000;
      const link = document.createElement("a");
      link.href = "/overseer-report/" + use.report_date + (use.edition > 1 ? "/" + use.edition : "") + "#" + use.finding_anchor;
      link.textContent = use.finding_text + " →";
      await paint();
      if (document.hidden || !node.isConnected || !inView(node) || performance.now() >= expires) { retry = 1; return; }
      node.replaceChildren("A later report acted on your answer. ", link);
      node.hidden = false;
      await paint();
      if (document.hidden || !node.isConnected || !inView(node) || performance.now() >= expires) {
        node.hidden = true;
        retry = 1;
        return;
      }
      const ack = await post("ack", key);
      if (ack.state !== "seen") { node.hidden = true; retry = 1; }
      else {
        const dismiss = document.createElement("button");
        dismiss.type = "button";
        dismiss.className = "btn";
        dismiss.textContent = "Dismiss";
        dismiss.addEventListener("click", () => {
          const reportLink = node.closest("section")?.querySelector("a:not(.today-answer-slot a)");
          node.parentElement.remove();
          reportLink?.focus();
          document.dispatchEvent(new CustomEvent("self-learn:release-reload"));
        });
        node.append(" ", dismiss);
        node.dataset.paintedNotice = "";
        delete node.dataset.answerNotice;
      }
    } catch {
      node.hidden = true;
      retry = 5;
    } finally {
      running.delete(node);
      if (node.hidden) document.dispatchEvent(new CustomEvent("self-learn:release-reload"));
      if (retry && node.isConnected) setTimeout(() => present(node), retry * 1000);
    }
  }
  function visible() {
    if (document.hidden) return;
    document.querySelectorAll("[data-answer-notice]").forEach(node => {
      observer.observe(node.parentElement);
      present(node);
    });
  }
  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) {
      const node = entry.target.querySelector("[data-answer-notice]");
      if (entry.isIntersecting && node) present(node);
      if (!node || !entry.target.isConnected) observer.unobserve(entry.target);
    }
  });
  window.addEventListener("pageshow", event => {
    if (event.persisted) document.querySelectorAll("[data-painted-notice]").forEach(node => node.remove());
    visible();
  });
  document.addEventListener("visibilitychange", visible);
  document.addEventListener("htmx:afterSwap", visible);
  visible();
})();
