/* Title editors use delegated handlers so a fragment can replace itself. */
function setLessonTitleEditing(widget, editing) {
  const button = widget.querySelector("[data-title-edit]");
  const form = widget.querySelector("[data-title-form]");
  const field = form.elements.namedItem("title");
  if (!editing) {
    field.value = field.dataset.currentTitle;
    form.querySelector("[role=alert]")?.remove();
    field.removeAttribute("aria-describedby");
  }
  form.hidden = !editing;
  button.hidden = editing;
  button.setAttribute("aria-expanded", String(editing));
  (editing ? field : button).focus();
}

document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-title-edit], [data-title-cancel]");
  if (button) setLessonTitleEditing(button.closest("[data-lesson-title]"), button.hasAttribute("data-title-edit"));
});

document.addEventListener("keydown", (event) => {
  const form = event.target.closest("[data-title-form]");
  if (event.key !== "Escape" || !form || form.hidden) return;
  event.preventDefault();
  event.stopImmediatePropagation();
  if (!form.classList.contains("htmx-request")) setLessonTitleEditing(form.closest("[data-lesson-title]"), false);
}, true);

document.addEventListener("htmx:afterSwap", (event) => {
  const widget = event.detail.elt;
  if (!widget.matches("[data-lesson-title]")) return;
  const focus = widget.querySelector("[data-title-form]:not([hidden]) input[name=title], [data-title-edit]:not([hidden])");
  if (focus) focus.focus();
});
