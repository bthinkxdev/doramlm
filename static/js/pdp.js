/* Product page: choosing a pack updates the price, stock note and ADD buttons. */
(function () {
  'use strict';

  var group = document.getElementById('variant-select-group');
  var buyBox = document.getElementById('purchase-actions-wrap');
  var bar = document.querySelector('[data-pdp-bar]');

  function amount(value) {
    var symbol = group ? group.getAttribute('data-currency-symbol') || '' : '';
    return (symbol + ' ' + parseFloat(value).toFixed(2).replace(/\.00$/, '')).trim();
  }

  function text(id, value) {
    var node = document.getElementById(id);
    if (node) node.textContent = value;
  }

  function showStock(data) {
    var note = document.getElementById('pdp-stock-text');
    if (!note) return;
    var low = data.is_in_stock && data.stock_quantity <= data.low_stock_threshold;
    note.className = 'jm-pdp-buybox__stock ' + (!data.is_in_stock ? 'is-out' : low ? 'is-low' : 'is-in');
    note.textContent = !data.is_in_stock ? 'Out of stock' : low ? 'Only ' + data.stock_quantity + ' left' : 'In stock';
  }

  function choose(radio) {
    var id = radio.value;
    var inStock = parseInt(radio.getAttribute('data-stock'), 10) > 0;
    var label = document.querySelector('label[for="' + radio.id + '"]');
    document.querySelectorAll('.pdp-variant-id-input').forEach(function (input) { input.value = id; });
    document.querySelectorAll('[data-pdp-control] [data-qc-control]').forEach(function (control) {
      control.dataset.variantId = id;
      var add = control.querySelector('[data-qc-add]');
      add.disabled = !inStock;
      add.textContent = inStock ? 'ADD' : 'Sold out';
    });
    var buyNow = document.querySelector('#buy-now-form button');
    if (buyNow) buyNow.disabled = !inStock;
    if (label) text('pdp-sticky-variant-name', label.textContent.trim());
    document.body.dispatchEvent(new CustomEvent('qc:redraw'));

    fetch(group.getAttribute('data-price-url') + '?quantity=1&variant_id=' + encodeURIComponent(id))
      .then(function (response) { return response.ok ? response.json() : null; })
      .then(function (data) {
        if (!data || !radio.checked) return;
        text('pdp-price-value', amount(data.price));
        text('pdp-sticky-price', amount(data.price));
        var mrp = document.getElementById('pdp-price-mrp');
        if (mrp) {
          var show = data.is_flash_sale !== 'true' && data.has_mrp_discount === 'true' && data.mrp;
          mrp.style.display = show ? 'inline' : 'none';
          if (show) mrp.textContent = amount(data.mrp);
        }
        showStock(data);
      })
      .catch(function () { /* the server prices the cart line either way */ });
  }

  if (group) {
    group.querySelectorAll('.variant-radio').forEach(function (radio) {
      radio.addEventListener('change', function () { choose(radio); });
    });
    var checked = group.querySelector('.variant-radio:checked');
    if (checked) choose(checked);
  }

  if (buyBox && bar && 'IntersectionObserver' in window) {
    new IntersectionObserver(function (entries) {
      var away = !entries[0].isIntersecting;
      bar.classList.toggle('is-visible', away);
      bar.setAttribute('aria-hidden', away ? 'false' : 'true');
      document.body.classList.toggle('qc-pdp-bar-open', away);
    }).observe(buyBox);
  }
})();
