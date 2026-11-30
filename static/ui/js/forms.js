/**
 * Progressive API forms: <form data-api="/api/v1/..." data-success="reload|redirect|reset">.
 * Success is shown only after the server confirms the operation.
 */
import { api } from './core/api.js';

function notice(form, kind, message) {
  let box = form.querySelector('[data-form-status]');
  if (!box) {
    box = document.createElement('div');
    box.setAttribute('data-form-status', '');
    form.prepend(box);
  }
  box.className = `alert alert-${kind}`;
  box.setAttribute('role', kind === 'danger' ? 'alert' : 'status');
  box.textContent = message;
}

function clearErrors(form) {
  form.querySelectorAll('.field-error[data-generated]').forEach((node) => node.remove());
  form.querySelectorAll('[aria-invalid]').forEach((node) => {
    node.removeAttribute('aria-invalid');
    node.classList.remove('is-invalid');
  });
}

function showFieldErrors(form, fields) {
  let first = null;
  Object.entries(fields).forEach(([name, messages]) => {
    const input = form.elements.namedItem(name);
    if (!input || !input.closest) return;
    input.setAttribute('aria-invalid', 'true');
    input.classList.add('is-invalid');
    const message = document.createElement('div');
    message.className = 'field-error';
    message.setAttribute('data-generated', '');
    message.textContent = Array.isArray(messages) ? messages.join(' ') : String(messages);
    (input.closest('.form-check') || input).after(message);
    first = first || input;
  });
  if (first) first.focus();
}

async function submit(form, button) {
  clearErrors(form);
  const data = new FormData(form);
  form.querySelectorAll('input[type="checkbox"][name]').forEach((box) => data.set(box.name, box.checked ? 'true' : 'false'));
  const buttons = form.querySelectorAll('button, input[type="submit"]');
  buttons.forEach((item) => { item.disabled = true; });
  const label = button ? button.innerHTML : '';
  if (button) button.innerHTML = '<span class="spinner-border spinner-border-sm" aria-hidden="true"></span> Working…';
  form.setAttribute('aria-busy', 'true');
  try {
    const result = await api(form.dataset.api, { method: 'POST', body: data });
    notice(form, 'success', (result && result.message) || 'Done.');
    const mode = form.dataset.success || 'reload';
    if (mode === 'redirect' && result && result.redirect) window.location.assign(result.redirect);
    else if (mode === 'reload') window.setTimeout(() => window.location.reload(), 900);
    else if (mode === 'reset') form.reset();
    if (mode === 'reload' || mode === 'redirect') return;
  } catch (error) {
    if (error.fields) showFieldErrors(form, error.fields);
    notice(form, 'danger', error.message);
  }
  buttons.forEach((item) => { item.disabled = false; });
  if (button) button.innerHTML = label;
  form.removeAttribute('aria-busy');
}

document.addEventListener('submit', (event) => {
  const form = event.target.closest('form[data-api]');
  if (!form) return;
  event.preventDefault();
  if (form.getAttribute('aria-busy') === 'true') return;
  const question = form.dataset.question;
  if (question && !window.confirm(question)) return;
  submit(form, event.submitter);
});

/* Show what a withdrawal will actually pay before it is requested. */
const amount = document.querySelector('[data-quote]');
if (amount) {
  const output = document.querySelector(amount.dataset.output);
  let timer;
  let controller;
  amount.addEventListener('input', () => {
    window.clearTimeout(timer);
    if (controller) controller.abort();
    output.textContent = '';
    if (!(Number(amount.value) > 0)) return;
    timer = window.setTimeout(async () => {
      controller = new AbortController();
      try {
        const quote = await api(`${amount.dataset.quote}?amount=${encodeURIComponent(amount.value)}`, { signal: controller.signal });
        output.textContent = `Charges ${quote.fee.display}, tax withheld ${quote.tax.display}. You will receive ${quote.net.display}.`;
      } catch (error) {
        if (error.name !== 'AbortError') output.textContent = error.message;
      }
    }, 350);
  });
}

function connectivity() {
  const banner = document.querySelector('[data-offline]');
  if (banner) banner.hidden = navigator.onLine;
}
window.addEventListener('online', connectivity);
window.addEventListener('offline', connectivity);
connectivity();
