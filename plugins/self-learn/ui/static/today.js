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
