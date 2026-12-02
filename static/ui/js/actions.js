/*
 * Declarative page actions, so no inline event handlers are needed (the Content Security Policy
 * blocks them).
 *
 *   data-confirm="Question?"     ask before a click or form submit proceeds
 *   data-prevent                 cancel the default action
 *   data-call="fn" data-arg="1"  call window.fn(arg or the element)
 *   data-autosubmit              submit the form when the value changes
 *   data-require="#id"           submit only when that field is not blank
 *   data-clear="#id"             empty that field, then submit
 *   data-dialog-open="id"       open that <dialog> as a pop-up; data-dialog-close closes the one it is in
 *   data-print / data-click="#id"
 *   data-fallback-src="url"      replacement for an image that fails to load
 */
(function () {
  'use strict';

  function argument(element) {
    var raw = element.getAttribute('data-arg');
    if (raw === null) return element;
    return /^-?\d+$/.test(raw) ? Number(raw) : raw;
  }

  /* Pop-ups: a button opens the <dialog> it names; the close button or a click outside closes it. */
  document.addEventListener('click', function (event) {
    var opener = event.target.closest('[data-dialog-open]');
    if (opener) {
      var dialog = document.getElementById(opener.getAttribute('data-dialog-open'));
      if (dialog && dialog.showModal) dialog.showModal();
      return;
    }
    if (event.target.closest('[data-dialog-close]')) {
      var open = event.target.closest('dialog');
      if (open) open.close();
      return;
    }
    if (event.target.tagName === 'DIALOG') event.target.close();
  });

  document.addEventListener('submit', function (event) {
    var form = event.target;
    var question = (event.submitter && event.submitter.getAttribute('data-confirm')) || form.getAttribute('data-confirm');
    if (question && !window.confirm(question)) {
      event.preventDefault();
      event.stopImmediatePropagation();
      return;
    }
    var required = form.getAttribute('data-require');
    if (required) {
      var field = document.querySelector(required);
      if (field && !field.value.trim()) event.preventDefault();
    }
  }, true);

  document.addEventListener('submit', function (event) {
    /* A second click while a normal form is posting must not send it twice. */
    var form = event.target;
    if (event.defaultPrevented || form.method !== 'post' || form.hasAttribute('data-allow-resubmit')) return;
    if (form.dataset.submitting) { event.preventDefault(); return; }
    form.dataset.submitting = '1';
    form.setAttribute('aria-busy', 'true');
    window.setTimeout(function () { delete form.dataset.submitting; form.removeAttribute('aria-busy'); }, 8000);
  });

  document.addEventListener('click', function (event) {
    var element = event.target.closest('[data-confirm],[data-prevent],[data-call],[data-require],[data-clear],[data-print],[data-click],[data-copy]');
    if (!element || element.tagName === 'FORM') return;
    if (element.hasAttribute('data-prevent')) event.preventDefault();
    var isSubmit = element.form && (element.type === 'submit');
    if (element.hasAttribute('data-confirm') && !isSubmit && !window.confirm(element.getAttribute('data-confirm'))) {
      event.preventDefault();
      event.stopImmediatePropagation();
      return;
    }
    var call = element.getAttribute('data-call');
    if (call && typeof window[call] === 'function') window[call](argument(element));
    if (element.hasAttribute('data-print')) window.print();
    var proxy = element.getAttribute('data-click');
    if (proxy) { var node = document.querySelector(proxy); if (node) node.click(); }
    var clear = element.getAttribute('data-clear');
    if (clear) {
      var input = document.querySelector(clear);
      if (input) { input.value = ''; input.form.requestSubmit(); }
    }
    var required = element.getAttribute('data-require');
    if (required) {
      var needed = document.querySelector(required);
      if (needed && needed.value.trim()) needed.form.requestSubmit();
    }
    var copy = element.getAttribute('data-copy');
    if (copy && navigator.clipboard) {
      navigator.clipboard.writeText(copy).then(function () {
        var label = element.textContent;
        element.textContent = 'Copied';
        window.setTimeout(function () { element.textContent = label; }, 1800);
      });
    }
  }, true);

  document.addEventListener('change', function (event) {
    var element = event.target;
    if (element.hasAttribute('data-autosubmit') && element.form) element.form.requestSubmit();
    var call = element.getAttribute('data-change');
    if (call && typeof window[call] === 'function') window[call](element);
  });

  function useFallback(image) {
    var fallback = image.getAttribute('data-fallback-src');
    if (!fallback || image.dataset.failed) return;
    image.dataset.failed = '1';
    image.classList.add('product-card-img--placeholder');
    image.src = fallback;
  }

  document.addEventListener('error', function (event) {
    if (event.target.tagName === 'IMG') useFallback(event.target);
  }, true);
  window.addEventListener('load', function () {
    document.querySelectorAll('img[data-fallback-src]').forEach(function (image) {
      if (image.complete && !image.naturalWidth) useFallback(image);
    });
  });
})();
