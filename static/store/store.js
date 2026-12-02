/*
 * Storefront behaviour: quick add to cart, cart bar, pack picker, delivery PIN, search and rails.
 * The server owns the cart. Every change is sent to it and the screen is redrawn from its answer.
 */
(function () {
  'use strict';

  var body = document.body;
  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  var csrf = csrfMeta ? csrfMeta.content : '';

  function all(selector, root) { return Array.prototype.slice.call((root || document).querySelectorAll(selector)); }
  function emit(name, detail) { body.dispatchEvent(new CustomEvent(name, { bubbles: true, detail: detail || {} })); }

  /* ---- messages ------------------------------------------------------------------------- */
  var toastTimer;
  function toast(message) {
    var box = document.querySelector('[data-qc-toast]');
    if (!box) return;
    box.textContent = message;
    box.hidden = false;
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(function () { box.hidden = true; }, 4000);
  }

  var FAILED = 'Something went wrong, please try again.';
  ['htmx:responseError', 'htmx:sendError', 'htmx:timeout'].forEach(function (name) {
    body.addEventListener(name, function () { toast(FAILED); });
  });
  var progress = document.getElementById('htmx-progress');
  var running = 0;
  function showProgress(event, change) {
    if (!progress || (event.detail.elt && event.detail.elt.closest && event.detail.elt.closest('[hx-indicator]'))) return;
    running = Math.max(0, running + change);
    progress.hidden = running === 0;
    progress.classList.toggle('is-active', running > 0);
  }
  body.addEventListener('htmx:beforeRequest', function (event) { showProgress(event, 1); });
  body.addEventListener('htmx:afterRequest', function (event) { showProgress(event, -1); });

  /* ---- cart ----------------------------------------------------------------------------- */
  var cart = { count: 0, subtotal: '', lines: [] };
  var busy = {};
  var loaded = false;

  function quantityOf(productId, variantId) {
    return cart.lines.reduce(function (total, line) {
      var same = String(line.product_id) === String(productId) &&
        (variantId === undefined || String(line.variant_id || '') === String(variantId));
      return total + (same ? line.quantity : 0);
    }, 0);
  }

  function drawControl(control) {
    var productId = control.dataset.productId;
    var picker = !!control.dataset.variants;
    var quantity = quantityOf(productId, picker ? undefined : (control.dataset.variantId || ''));
    var add = control.querySelector('[data-qc-add]');
    var stepper = control.querySelector('.qc-add__stepper');
    add.hidden = quantity > 0;
    stepper.hidden = quantity === 0;
    control.querySelector('[data-qc-qty]').textContent = quantity;
  }

  function drawCart() {
    all('[data-qc-control]').forEach(drawControl);
    var bar = document.querySelector('[data-qc-cartbar]');
    var label = bar ? cart.count + ' ' + (cart.count === 1 ? bar.dataset.one : bar.dataset.many) : '';
    if (bar) {
      bar.hidden = cart.count === 0;
      bar.querySelector('[data-qc-cartbar-total]').textContent = cart.subtotal;
      bar.querySelector('[data-qc-cartbar-count]').textContent = label;
    }
    body.classList.toggle('qc-has-cart', cart.count > 0 && !!bar);
    all('[data-qc-cart-count]').forEach(function (node) {
      node.textContent = cart.count;
      node.hidden = cart.count === 0;
    });
    all('[data-qc-cart-text]').forEach(function (node) {
      node.textContent = cart.count ? cart.subtotal : node.dataset.empty;
    });
  }

  function receive(data) {
    cart = { count: data.count, subtotal: data.subtotal, lines: data.lines };
    loaded = true;
    drawCart();
  }

  function refresh() {
    return fetch('/cart/status/', { credentials: 'same-origin', cache: 'no-store' })
      .then(function (response) { return response.ok ? response.json() : null; })
      .then(function (data) { if (data) receive(data); })
      .catch(function () { /* the buttons keep their last state */ });
  }

  function setQuantity(control, quantity) {
    var productId = control.dataset.productId;
    var variantId = control.dataset.variantId || '';
    var key = productId + ':' + variantId;
    if (busy[key]) return;
    busy[key] = true;
    control.setAttribute('aria-busy', 'true');
    fetch('/cart/set/', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'X-CSRFToken': csrf },
      body: new URLSearchParams({ product_id: productId, variant_id: variantId, quantity: quantity })
    }).then(function (response) {
      return response.json().then(function (data) {
        if (!response.ok) throw new Error(data.error || FAILED);
        return data;
      });
    }).then(function (data) {
      receive(data);
      if (data.error) toast(data.error);
      if (data.event) emit('mpxEvent', data.event);
      // The cart drawer and the cart page redraw themselves from this.
      emit('cartUpdated', { source: 'store' });
    }).catch(function (error) {
      toast(error.message || FAILED);
    }).finally(function () {
      delete busy[key];
      control.removeAttribute('aria-busy');
    });
  }

  /* ---- pack picker ---------------------------------------------------------------------- */
  function money(list, amount) {
    var rate = parseFloat(list.dataset.rate) || 1;
    var value = Math.round(parseFloat(amount) / rate * 100) / 100;
    return (list.dataset.symbol + ' ' + value.toFixed(2).replace(/\.00$/, '')).trim();
  }

  function element(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  function openPicker(control) {
    var sheet = document.getElementById('qc-sheet');
    var variants = [];
    try { variants = JSON.parse(control.dataset.variants); } catch (error) { return; }
    if (!sheet || !window.bootstrap) return;
    var list = sheet.querySelector('.qc-options');
    sheet.querySelector('#qc-sheet-title').textContent = control.dataset.name;
    list.replaceChildren.apply(list, variants.map(function (variant) {
      var row = element('li', 'qc-options__row');
      var text = element('div');
      text.appendChild(element('span', 'qc-options__name', variant.name));
      var price = element('span', 'qc-card__price');
      price.appendChild(element('strong', '', money(list, variant.price)));
      if (variant.mrp) price.appendChild(element('s', '', money(list, variant.mrp)));
      if (variant.discount > 0) price.appendChild(element('em', 'qc-options__off', variant.discount + '% OFF'));
      text.appendChild(price);
      row.appendChild(text);

      var add = element('div', 'qc-add');
      add.setAttribute('data-qc-control', '');
      add.dataset.productId = control.dataset.productId;
      add.dataset.variantId = variant.id;
      var button = element('button', 'qc-add__btn', variant.stock > 0 ? list.dataset.add : list.dataset.out);
      button.type = 'button';
      button.disabled = variant.stock <= 0;
      button.setAttribute('data-qc-add', '');
      button.setAttribute('aria-label', list.dataset.add + ' ' + variant.name);
      var stepper = element('div', 'qc-add__stepper');
      [['-1', '−', list.dataset.less], null, ['1', '+', list.dataset.more]].forEach(function (part) {
        if (!part) { var out = element('output', '', '0'); out.setAttribute('data-qc-qty', ''); stepper.appendChild(out); return; }
        var step = element('button', '', part[1]);
        step.type = 'button';
        step.dataset.qcStep = part[0];
        step.setAttribute('aria-label', part[2] + ' ' + variant.name);
        stepper.appendChild(step);
      });
      add.appendChild(button);
      add.appendChild(stepper);
      row.appendChild(add);
      drawControl(add);
      return row;
    }));
    window.bootstrap.Modal.getOrCreateInstance(sheet).show();
  }

  document.addEventListener('click', function (event) {
    var button = event.target.closest('[data-qc-add], [data-qc-step]');
    if (!button) return;
    var control = button.closest('[data-qc-control]');
    if (!control) return;
    event.preventDefault();
    if (control.dataset.variants) { openPicker(control); return; }
    // Until the first answer arrives the current quantity is unknown.
    (loaded ? Promise.resolve() : refresh()).then(function () {
      var current = quantityOf(control.dataset.productId, control.dataset.variantId || '');
      var step = button.hasAttribute('data-qc-add') ? 1 : parseInt(button.dataset.qcStep, 10);
      setQuantity(control, Math.max(0, current + step));
    });
  });

  // Changes made elsewhere (drawer, cart page, product page forms) redraw the buttons.
  ['cartUpdated', 'cartItemAdded', 'cartItemRemoved'].forEach(function (name) {
    body.addEventListener(name, function (event) {
      if (!event.detail || event.detail.source !== 'store') refresh();
    });
  });
  body.addEventListener('qc:redraw', drawCart);
  window.addEventListener('pageshow', refresh);
  document.addEventListener('visibilitychange', function () { if (document.visibilityState === 'visible') refresh(); });

  /* ---- cart drawer ---------------------------------------------------------------------- */
  var drawerScroll = 0;
  body.addEventListener('htmx:beforeSwap', function (event) {
    var scroller = event.detail.target && event.detail.target.id === 'cart-drawer-body' && event.detail.target.querySelector('.cart-drawer-scroll');
    if (scroller) drawerScroll = scroller.scrollTop;
  });
  var drawer = document.getElementById('cartOffcanvas');
  if (drawer) {
    drawer.addEventListener('shown.bs.offcanvas', function () {
      var target = document.getElementById('cart-drawer-body');
      if (target && target.dataset.drawerHydrated !== 'true' && window.htmx) {
        window.htmx.ajax('GET', target.getAttribute('hx-get'), { target: '#cart-drawer-body', swap: 'innerHTML' });
        target.dataset.drawerHydrated = 'true';
      }
    });
  }

  /* ---- delivery PIN, remembered in this browser ----------------------------------------- */
  var PIN_KEY = 'qc_delivery';
  function savedPin() {
    try { return JSON.parse(window.localStorage.getItem(PIN_KEY) || 'null'); } catch (error) { return null; }
  }
  function drawPin() {
    var saved = savedPin();
    all('[data-qc-location]').forEach(function (node) {
      if (saved && saved.pin) node.textContent = saved.area ? saved.area + ', ' + saved.pin : saved.pin;
    });
  }
  function savePin(value) {
    try { window.localStorage.setItem(PIN_KEY, JSON.stringify(value)); } catch (error) { /* private window */ }
    drawPin();
  }
  var pinForm = document.querySelector('[data-qc-pin-form]');
  if (pinForm) {
    pinForm.addEventListener('submit', function (event) {
      event.preventDefault();
      var pin = pinForm.querySelector('input').value.trim();
      var problem = pinForm.querySelector('[data-qc-pin-error]');
      if (!/^[1-9]\d{5}$/.test(pin)) {
        problem.textContent = pinForm.dataset.invalid;
        problem.hidden = false;
        return;
      }
      problem.hidden = true;
      savePin({ pin: pin, area: '' });
      var modal = document.getElementById('qc-pin');
      if (window.bootstrap) window.bootstrap.Modal.getOrCreateInstance(modal).hide();
      // The area name is a nicety; the PIN is already saved if the lookup fails.
      fetch('https://api.postalpincode.in/pincode/' + pin)
        .then(function (response) { return response.ok ? response.json() : null; })
        .then(function (data) {
          var office = data && data[0] && data[0].PostOffice && data[0].PostOffice[0];
          if (office && office.District) savePin({ pin: pin, area: office.District });
        })
        .catch(function () {});
    });
  }
  drawPin();
  function prefillCheckout() {
    var field = document.querySelector('input[name="guest_pincode"]');
    var saved = savedPin();
    if (field && !field.value && saved && saved.pin) {
      field.value = saved.pin;
      field.dispatchEvent(new Event('input', { bubbles: true }));
    }
  }
  // After the checkout's own listeners are in place, so the post office list loads too.
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { window.setTimeout(prefillCheckout, 0); });
  } else {
    window.setTimeout(prefillCheckout, 0);
  }

  /* ---- search --------------------------------------------------------------------------- */
  var searchInput = document.getElementById('site-search-input');
  function results() { return document.getElementById('search-suggestions'); }
  function closeSuggestions() {
    if (!searchInput || !results()) return;
    results().replaceChildren();
    searchInput.setAttribute('aria-expanded', 'false');
  }
  function markSuggestion(links, index) {
    links.forEach(function (link, i) { link.classList.toggle('is-active', i === index); });
    searchInput.dataset.activeSuggestion = String(index);
    if (links[index]) links[index].scrollIntoView({ block: 'nearest' });
  }
  if (searchInput) {
    searchInput.addEventListener('keydown', function (event) {
      var links = all('.search-suggestion-link', results());
      var active = parseInt(searchInput.dataset.activeSuggestion || '-1', 10);
      if (event.key === 'Escape') { event.preventDefault(); closeSuggestions(); }
      else if (links.length && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
        event.preventDefault();
        var next = event.key === 'ArrowDown' ? active + 1 : active - 1;
        markSuggestion(links, (next + links.length) % links.length);
      } else if (event.key === 'Enter' && links[active]) {
        event.preventDefault();
        window.location.href = links[active].href;
      }
    });
    searchInput.addEventListener('input', function () { if (!searchInput.value.trim()) closeSuggestions(); });
    searchInput.addEventListener('blur', function () {
      window.setTimeout(function () {
        if (results() && document.activeElement !== searchInput && !results().contains(document.activeElement)) closeSuggestions();
      }, 150);
    });
    body.addEventListener('htmx:afterSwap', function (event) {
      if (event.detail.target && event.detail.target.id === 'search-suggestions') {
        delete searchInput.dataset.activeSuggestion;
        searchInput.setAttribute('aria-expanded', results().children.length ? 'true' : 'false');
      }
    });
    // "Search for 'Cleaning'": take turns showing the shop's categories as examples.
    var hints = (searchInput.dataset.qcSearchHints || '').split('|').filter(Boolean);
    if (hints.length && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      var plain = searchInput.placeholder;
      var turn = 0;
      // Once, in under five seconds, so nothing keeps moving beside the page's content.
      var shown = hints.slice(0, 3);
      var timer = window.setInterval(function () {
        if (turn >= shown.length || document.activeElement === searchInput) {
          searchInput.placeholder = plain;
          window.clearInterval(timer);
          return;
        }
        searchInput.placeholder = plain + ' like “' + shown[turn] + '”';
        turn += 1;
      }, 1200);
    }
  }

  var overlay = document.getElementById('mobile-search-overlay');
  var opener = document.getElementById('mobile-search-open');
  var mobileInput = document.getElementById('mobile-search-input');
  if (overlay && opener && mobileInput) {
    var clear = document.getElementById('mobile-search-clear');
    var mobileResults = document.getElementById('mobile-search-results');
    var setOpen = function (open) {
      overlay.classList.toggle('is-open', open);
      overlay.setAttribute('aria-hidden', open ? 'false' : 'true');
      body.classList.toggle('mobile-search-open', open);
      opener.setAttribute('aria-expanded', open ? 'true' : 'false');
      if (open) window.setTimeout(function () { mobileInput.focus({ preventScroll: true }); }, 120);
      else mobileInput.blur();
    };
    opener.addEventListener('click', function () { setOpen(true); });
    all('[data-search-dismiss]', overlay).forEach(function (node) { node.addEventListener('click', function () { setOpen(false); }); });
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && overlay.classList.contains('is-open')) setOpen(false);
    });
    var syncClear = function () { clear.hidden = !mobileInput.value.trim(); };
    mobileInput.addEventListener('input', function () { syncClear(); if (!mobileInput.value.trim()) mobileResults.replaceChildren(); });
    clear.addEventListener('click', function () { mobileInput.value = ''; mobileResults.replaceChildren(); syncClear(); mobileInput.focus(); });
  }

  /* ---- horizontal rails ----------------------------------------------------------------- */
  function initRails() {
    all('.qc-rail, .brand-rail').forEach(function (rail) {
      if (rail.dataset.ready) return;
      var track = rail.querySelector('[data-rail-track], [data-brand-track]');
      var prev = rail.querySelector('[data-rail-scroll="prev"], [data-brand-scroll="prev"]');
      var next = rail.querySelector('[data-rail-scroll="next"], [data-brand-scroll="next"]');
      if (!track || !prev || !next) return;
      rail.dataset.ready = '1';
      var update = function () {
        var end = track.scrollWidth - track.clientWidth - 1;
        prev.disabled = track.scrollLeft <= 0;
        next.disabled = end <= 0 || track.scrollLeft >= end;
      };
      prev.addEventListener('click', function () { track.scrollBy({ left: -track.clientWidth * 0.8, behavior: 'smooth' }); });
      next.addEventListener('click', function () { track.scrollBy({ left: track.clientWidth * 0.8, behavior: 'smooth' }); });
      track.addEventListener('scroll', update, { passive: true });
      window.addEventListener('resize', update);
      update();
    });
  }

  /* ---- wishlist ------------------------------------------------------------------------- */
  body.addEventListener('wishlistUpdated', function (event) {
    var detail = event.detail || {};
    all('[data-qc-wish], [data-jm-wish-btn]').forEach(function (button) {
      if (String(button.dataset.productId) !== String(detail.product_id)) return;
      button.classList.toggle('is-active', !!detail.added);
      button.setAttribute('aria-pressed', detail.added ? 'true' : 'false');
      var svg = button.querySelector('svg');
      if (svg && button.hasAttribute('data-jm-wish-btn')) svg.setAttribute('fill', detail.added ? 'currentColor' : 'none');
      // On the wishlist page an item taken off the list leaves the screen.
      var item = button.closest('.product-grid-item');
      if (!detail.added && item && window.location.pathname.indexOf('/wishlist') !== -1) {
        item.remove();
        if (!document.querySelector('.product-grid-item')) window.location.reload();
      }
    });
  });

  /* ---- page parts that are re-drawn ------------------------------------------------------ */
  function initPage() {
    initRails();
    all('.thumb-btn').forEach(function (button) {
      if (button.dataset.ready) return;
      button.dataset.ready = '1';
      button.addEventListener('click', function () {
        var main = document.getElementById('main-pdp-image');
        if (main) main.src = button.dataset.full;
        all('.thumb-btn').forEach(function (other) { other.classList.toggle('is-active', other === button); other.classList.toggle('active', other === button); });
      });
    });
  }
  body.addEventListener('htmx:afterSwap', function () { initPage(); if (loaded) drawCart(); });
  body.addEventListener('preferencesUpdated', function (event) {
    if (event.detail && event.detail.lang) {
      document.documentElement.lang = event.detail.lang;
      document.documentElement.dir = event.detail.dir || 'ltr';
    }
  });
  body.addEventListener('htmx:afterSettle', function (event) {
    // After filtering or paging, bring the top of the new list into view.
    if (event.detail.target && event.detail.target.id === 'product-grid') {
      var top = event.detail.target.getBoundingClientRect().top + window.scrollY - 140;
      if (window.scrollY > top) window.scrollTo({ top: Math.max(0, top), behavior: 'smooth' });
    }
  });
  initPage();
})();
