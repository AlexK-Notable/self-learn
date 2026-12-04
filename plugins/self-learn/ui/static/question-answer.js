/* Each instance owns its selection, preview and retry token. Selecting a radio
   does no I/O. The CLI checks attribution and serializes the confirmed write. */
(() => {
  const previews = new WeakMap();
  document.addEventListener("change", event => {
    const radio = event.target;
    const widget = radio.closest("[data-question-answer]");
    if (widget) widget.dataset.editing = "";
    if (radio.matches('input[type=radio][data-option-index]')) {
      radio.form.querySelector("[data-confirm-choice]").disabled = false;
    }
  });

  document.addEventListener("htmx:configRequest", event => {
    const {elt, parameters, path} = event.detail;
    if (!path.endsWith("/answer")) return;
    const widget = elt.closest("[data-question-answer]") ||
      (elt.closest("[data-draft-card]") && document.querySelector("#ws-answer[data-question-answer]"));
    if (!widget) return;
    const guards = widget.querySelector('input[name="submission_token"]');
    if (!guards) {
      event.preventDefault();
      widget.querySelector("[data-delivery-status]").textContent =
        "Draft not sent. Open the answer for editing before sending it.";
      return;
    }
    if (!guards.value) guards.value = crypto.randomUUID();
    for (const name of ["submission_token", "question_version", "expected_revision",
                        "subject_id", "instance_id", "report_id"]) {
      parameters[name] = guards.form.elements.namedItem(name).value;
    }
  });

  document.addEventListener("input", event => {
    const box = event.target;
    const widget = box.closest("[data-question-answer]");
    if (widget) widget.dataset.editing = "";
    if (!widget || box.tagName !== "TEXTAREA" || box.id === "ws-reply-text") return;
    const line = widget.querySelector("[data-provenance-line]");
    const text = box.value;
    const previous = previews.get(box);
    if (previous) { clearTimeout(previous.timer); previous.controller.abort(); }
    const controller = new AbortController();
    line.textContent = "Checking attribution…";
    const timer = setTimeout(async () => {
      try {
        const response = await fetch("/inbox/" + encodeURIComponent(widget.dataset.item) + "/provenance", {
          method: "POST", headers: {"HX-Request": "true"},
          body: new URLSearchParams({text}), signal: controller.signal
        });
        if (!response.ok) throw Error();
        const preview = await response.json();
        if (!controller.signal.aborted) line.textContent = preview.line;
      } catch {
        if (!controller.signal.aborted) line.textContent = "Attribution could not be checked.";
      }
    }, 200);
    previews.set(box, {timer, controller});
  });

  // Refresh clean questions on return to the tab. A selected option, a draft,
  // an armed confirmation or a request in flight stays under its owner's control.
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    for (const widget of document.querySelectorAll("[data-current-url]:not([data-editing])")) {
      if (widget.querySelector(".htmx-request, input:checked") || widget.querySelector("textarea")?.value) continue;
      htmx.ajax("GET", widget.dataset.currentUrl, {target: widget, swap: "outerHTML"});
    }
  });

  function passiveRead(detail) {
    return new URL(detail.pathInfo?.requestPath || detail.requestConfig?.path || "/", location.href)
      .searchParams.get("view") === "current";
  }
  document.addEventListener("htmx:beforeSwap", event => {
    const widget = event.detail.target;
    if (passiveRead(event.detail) && widget.matches("[data-question-answer]") &&
        (!widget.isConnected || widget.hasAttribute("data-editing") || widget.contains(document.activeElement))) {
      event.detail.shouldSwap = false;
    }
  });
  function lostReply(event) {
    const widget = event.detail.elt.closest("[data-question-answer]");
    if (widget && !passiveRead(event.detail)) {
      widget.querySelector("[data-delivery-status]").textContent =
        "The reply did not arrive. Check the saved answer in Inbox before changing your submission.";
    }
  }
  document.addEventListener("htmx:sendError", lostReply);
  document.addEventListener("htmx:timeout", lostReply);
  document.addEventListener("htmx:afterSettle", event => {
    if (passiveRead(event.detail)) return;
    const widget = event.detail.elt.closest("[data-question-answer]");
    if (!widget || widget.id === "ws-answer") return;
    (widget.querySelector("[data-armed-cancel], textarea") || widget).focus({preventScroll:true});
  });
  document.addEventListener("keydown", event => {
    const widget = event.target.closest("[data-question-answer]");
    if (event.key === "Escape" && widget && widget.id !== "ws-answer") {
      widget.querySelector("[data-armed-cancel]")?.click();
    }
  });
})();
