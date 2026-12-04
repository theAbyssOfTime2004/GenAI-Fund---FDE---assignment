// Show that a slow action has started, and stop double submits (for example a second Send).
document.addEventListener('submit', function (event) {
  const form = event.target;
  const button = event.submitter;
  if (!button || form.dataset.submitting === 'yes' || event.defaultPrevented) {
    if (form.dataset.submitting === 'yes') event.preventDefault();
    return;
  }
  form.dataset.submitting = 'yes';
  // A disabled button is not sent, so keep its name/value (e.g. action=approved).
  if (button.name) {
    const keep = document.createElement('input');
    keep.type = 'hidden'; keep.name = button.name; keep.value = button.value;
    form.appendChild(keep);
  }
  const label = button.dataset.busy || 'Working…';
  setTimeout(function () {
    button.disabled = true;
    button.classList.add('busy');
    button.innerHTML = '<span class="spinner" aria-hidden="true"></span>' + label;
    const note = form.querySelector('[data-busy-note]');
    if (note) note.hidden = false;
  }, 0);
});
// Coming back with the browser Back button: make buttons usable again.
window.addEventListener('pageshow', function (event) {
  if (!event.persisted) return;
  document.querySelectorAll('form[data-submitting]').forEach(function (form) { delete form.dataset.submitting; });
  document.querySelectorAll('.button.busy').forEach(function (button) { button.disabled = false; button.classList.remove('busy'); });
});
