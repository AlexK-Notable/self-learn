(function () {
  "use strict";
  const narrow = window.matchMedia("(max-width: 700px)");
  function fitDirectory() {
    const directory = document.querySelector("[data-library-directory]");
    if (!directory) return;
    if (narrow.matches && directory.contains(document.activeElement)) directory.querySelector("summary").focus();
    directory.open = !narrow.matches;
  }
  fitDirectory();
  narrow.addEventListener("change", fitDirectory);
  document.addEventListener("toggle", event => {
    const row = event.target;
    if (row instanceof HTMLDetailsElement && row.open && row.matches(".library-row")) {
      const wording = row.querySelector("[data-wording]");
      if (wording && window.htmx) window.htmx.trigger(wording, "read-wording");
    }
  }, true);
  // Show the first appended row to a keyboard reader when the button it
  // replaced held focus. A changed generation supplies a new first row.
  const continuations = new WeakMap();
  document.addEventListener("htmx:beforeRequest", event => {
    const button = event.detail.elt;
    if (button.closest(".library-more") && document.activeElement === button) {
      continuations.set(event.detail.xhr, document.querySelectorAll(".library-row").length);
    }
  });
  document.addEventListener("self-learn:refresh", event => {
    const editor = document.querySelector("[data-title-form]:not([hidden])");
    // Preserve the displayed cursor and any appended pages across a ledger update.
    if (editor || document.querySelector(".library-more") || document.querySelectorAll(".library-row").length > 50) {
      event.preventDefault();
    }
  });
  const directoryState = new WeakMap();
  document.addEventListener("htmx:beforeSwap", event => {
    if (event.detail.target.id === "library-frame") {
      directoryState.set(event.detail.xhr, document.querySelector("[data-library-directory]")?.open);
    }
  });
  document.addEventListener("htmx:afterSwap", event => {
    if (!directoryState.has(event.detail.xhr)) return;
    const dir = document.querySelector("[data-library-directory]");
    if (dir) dir.open = directoryState.get(event.detail.xhr) ?? !narrow.matches;
    directoryState.delete(event.detail.xhr);
  });
  document.addEventListener("htmx:afterSettle", event => {
    const count = continuations.get(event.detail.xhr);
    if (count !== undefined) {
      continuations.delete(event.detail.xhr);
      const target = event.detail.xhr.getResponseHeader("HX-Retarget");
      const row = document.querySelectorAll(".library-row summary")[target ? 0 : count];
      (row || document.querySelector(".library-more button, .library-more a"))?.focus();
    }
  });
})();
