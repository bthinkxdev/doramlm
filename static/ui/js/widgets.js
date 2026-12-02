/*
 * Accessible dialogs, drawers, menus, accordions, carousels and notices.
 *
 * Markup uses data-bs-* attributes; page scripts may also call window.bootstrap.<Widget>.
 */
(function () {
  'use strict';

  var FOCUSABLE = 'a[href],button:not([disabled]),input:not([disabled]):not([type="hidden"]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';
  var stores = new Map();
  var openLayers = [];

  function emit(element, name, detail) {
    var event = new CustomEvent(name, { bubbles: true, cancelable: true, detail: detail });
    return element.dispatchEvent(event);
  }

  function makeStatics(Widget) {
    var store = new WeakMap();
    stores.set(Widget, store);
    Widget.getInstance = function (element) { return store.get(element) || null; };
    Widget.getOrCreateInstance = function (element, options) {
      return store.get(element) || new Widget(element, options);
    };
    return Widget;
  }

  function remember(Widget, element, instance) { stores.get(Widget).set(element, instance); }

  /* ---- layers: modal dialog and off-canvas drawer ------------------------------------- */
  function layerWidget(kind) {
    var Widget = function (element) {
      this.element = element;
      this.kind = kind;
      remember(Widget, element, this);
    };
    makeStatics(Widget);
    Widget.prototype.show = function () {
      var element = this.element;
      if (element.classList.contains('show') || !emit(element, 'show.bs.' + kind)) return;
      this.returnFocus = document.activeElement;
      this.backdrop = document.createElement('div');
      this.backdrop.className = kind + '-backdrop show';
      this.backdrop.addEventListener('click', this.hide.bind(this));
      document.body.appendChild(this.backdrop);
      element.classList.add('show');
      element.style.display = kind === 'modal' ? 'block' : 'flex';
      element.setAttribute('aria-modal', 'true');
      element.setAttribute('role', 'dialog');
      element.removeAttribute('aria-hidden');
      element.tabIndex = -1;
      document.body.classList.add('modal-open');
      openLayers.push(this);
      var first = element.querySelector('[autofocus]') || element.querySelector(FOCUSABLE) || element;
      window.setTimeout(function () { first.focus({ preventScroll: true }); emit(element, 'shown.bs.' + kind); }, 30);
    };
    Widget.prototype.hide = function () {
      var element = this.element;
      if (!element.classList.contains('show') || !emit(element, 'hide.bs.' + kind)) return;
      element.classList.remove('show');
      element.style.display = '';
      element.removeAttribute('aria-modal');
      element.setAttribute('aria-hidden', 'true');
      if (this.backdrop) this.backdrop.remove();
      openLayers = openLayers.filter(function (layer) { return layer !== this; }, this);
      if (!openLayers.length) document.body.classList.remove('modal-open');
      if (this.returnFocus && this.returnFocus.isConnected) this.returnFocus.focus({ preventScroll: true });
      emit(element, 'hidden.bs.' + kind);
    };
    Widget.prototype.toggle = function () {
      if (this.element.classList.contains('show')) this.hide(); else this.show();
    };
    return Widget;
  }

  var Modal = layerWidget('modal');
  var Offcanvas = layerWidget('offcanvas');

  /* ---- collapse ------------------------------------------------------------------------- */
  var Collapse = makeStatics(function Collapse(element) {
    this.element = element;
    remember(Collapse, element, this);
  });
  Collapse.prototype.set = function (open) {
    var element = this.element;
    if (open) {
      var parentSelector = element.getAttribute('data-bs-parent');
      var parent = parentSelector && element.closest(parentSelector);
      if (parent) {
        parent.querySelectorAll('.collapse.show').forEach(function (other) {
          if (other !== element && other.getAttribute('data-bs-parent') === parentSelector) {
            Collapse.getOrCreateInstance(other).set(false);
          }
        });
      }
    }
    element.classList.toggle('show', open);
    document.querySelectorAll('[data-bs-toggle="collapse"]').forEach(function (toggle) {
      var selector = toggle.getAttribute('data-bs-target') || toggle.getAttribute('href');
      if (selector && selector === '#' + element.id) {
        toggle.setAttribute('aria-expanded', String(open));
        toggle.classList.toggle('collapsed', !open);
      }
    });
    emit(element, open ? 'shown.bs.collapse' : 'hidden.bs.collapse');
  };
  Collapse.prototype.show = function () { this.set(true); };
  Collapse.prototype.hide = function () { this.set(false); };
  Collapse.prototype.toggle = function () { this.set(!this.element.classList.contains('show')); };

  /* ---- dropdown ------------------------------------------------------------------------- */
  var Dropdown = makeStatics(function Dropdown(toggle) {
    this.toggleElement = toggle;
    this.menu = toggle.parentElement.querySelector('.dropdown-menu');
    remember(Dropdown, toggle, this);
  });
  Dropdown.prototype.set = function (open) {
    if (!this.menu) return;
    this.menu.classList.toggle('show', open);
    this.toggleElement.classList.toggle('show', open);
    this.toggleElement.setAttribute('aria-expanded', String(open));
  };
  Dropdown.prototype.show = function () { this.set(true); };
  Dropdown.prototype.hide = function () { this.set(false); };
  Dropdown.prototype.toggle = function () { this.set(!(this.menu && this.menu.classList.contains('show'))); };

  function closeDropdowns(except) {
    document.querySelectorAll('[data-bs-toggle="dropdown"].show').forEach(function (toggle) {
      if (toggle !== except) Dropdown.getOrCreateInstance(toggle).hide();
    });
  }

  /* ---- carousel ------------------------------------------------------------------------- */
  var Carousel = makeStatics(function Carousel(element, options) {
    this.element = element;
    var interval = element.getAttribute('data-bs-interval');
    this.interval = interval === 'false' ? 0 : parseInt(interval, 10) || (options && options.interval) || 5000;
    remember(Carousel, element, this);
    var self = this;
    var reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (element.getAttribute('data-bs-ride') === 'carousel' && !reduced) {
      this.cycle();
      ['mouseenter', 'focusin'].forEach(function (name) { element.addEventListener(name, function () { self.pause(); }); });
      ['mouseleave', 'focusout'].forEach(function (name) { element.addEventListener(name, function () { self.cycle(); }); });
    }
    var startX = null;
    element.addEventListener('touchstart', function (event) { startX = event.touches[0].clientX; }, { passive: true });
    element.addEventListener('touchend', function (event) {
      if (startX === null) return;
      var distance = event.changedTouches[0].clientX - startX;
      startX = null;
      if (Math.abs(distance) > 40) self.to(self.index() + (distance < 0 ? 1 : -1));
    }, { passive: true });
  });
  Carousel.prototype.items = function () {
    return Array.prototype.slice.call(this.element.querySelectorAll('.carousel-item'));
  };
  Carousel.prototype.index = function () {
    return Math.max(0, this.items().findIndex(function (item) { return item.classList.contains('active'); }));
  };
  Carousel.prototype.to = function (target) {
    var items = this.items();
    if (!items.length) return;
    var from = this.index();
    var next = ((target % items.length) + items.length) % items.length;
    if (next === from) return;
    var detail = { from: from, to: next, relatedTarget: items[next] };
    emit(this.element, 'slide.bs.carousel', detail);
    items[from].classList.remove('active');
    items[next].classList.add('active');
    this.element.querySelectorAll('[data-bs-slide-to]').forEach(function (button) {
      var active = Number(button.getAttribute('data-bs-slide-to')) === next;
      button.classList.toggle('active', active);
      if (active) button.setAttribute('aria-current', 'true'); else button.removeAttribute('aria-current');
    });
    emit(this.element, 'slid.bs.carousel', detail);
  };
  Carousel.prototype.next = function () { this.to(this.index() + 1); };
  Carousel.prototype.prev = function () { this.to(this.index() - 1); };
  Carousel.prototype.pause = function () { window.clearInterval(this.timer); };
  Carousel.prototype.cycle = function () {
    this.pause();
    if (this.interval && !this.stopped) this.timer = window.setInterval(this.next.bind(this), this.interval);
  };
  /* The visitor's own pause: it stays until they press the button again. */
  Carousel.prototype.setStopped = function (stopped) {
    this.stopped = stopped;
    if (stopped) this.pause(); else this.cycle();
    this.element.querySelectorAll('video').forEach(function (video) {
      if (stopped) video.pause(); else video.play().catch(function () {});
    });
    var button = this.element.querySelector('[data-carousel-pause]');
    if (button) {
      button.setAttribute('aria-pressed', String(stopped));
      button.setAttribute('aria-label', button.getAttribute(stopped ? 'data-label-play' : 'data-label-pause'));
    }
  };

  /* ---- toast ---------------------------------------------------------------------------- */
  var Toast = makeStatics(function Toast(element, options) {
    this.element = element;
    this.options = options || {};
    remember(Toast, element, this);
  });
  Toast.prototype.show = function () {
    this.element.classList.add('show');
    if (this.options.autohide !== false) {
      window.setTimeout(this.hide.bind(this), this.options.delay || 5000);
    }
  };
  Toast.prototype.hide = function () {
    if (!this.element.classList.contains('show')) return;
    this.element.classList.remove('show');
    emit(this.element, 'hidden.bs.toast');
  };

  /* ---- delegated events ------------------------------------------------------------------ */
  function targetOf(trigger) {
    var selector = trigger.getAttribute('data-bs-target') || trigger.getAttribute('href');
    if (!selector || selector.charAt(0) !== '#' || selector.length < 2) return null;
    return document.querySelector(selector);
  }

  document.addEventListener('click', function (event) {
    var dismiss = event.target.closest('[data-bs-dismiss]');
    if (dismiss) {
      var kind = dismiss.getAttribute('data-bs-dismiss');
      var host = targetOf(dismiss) || dismiss.closest('.' + kind);
      if (host) {
        if (kind === 'modal') Modal.getOrCreateInstance(host).hide();
        if (kind === 'offcanvas') Offcanvas.getOrCreateInstance(host).hide();
        if (kind === 'toast') Toast.getOrCreateInstance(host).hide();
        if (kind === 'alert') host.remove();
      }
    }

    var toggle = event.target.closest('[data-bs-toggle]');
    var type = toggle && toggle.getAttribute('data-bs-toggle');
    closeDropdowns(type === 'dropdown' ? toggle : undefined);
    if (type === 'dropdown') {
      event.preventDefault();
      Dropdown.getOrCreateInstance(toggle).toggle();
    } else if (type === 'modal' || type === 'offcanvas' || type === 'collapse') {
      var target = targetOf(toggle);
      if (target) {
        event.preventDefault();
        var Widget = type === 'modal' ? Modal : type === 'offcanvas' ? Offcanvas : Collapse;
        Widget.getOrCreateInstance(target).toggle();
      }
    }

    var pauser = event.target.closest('[data-carousel-pause]');
    if (pauser && pauser.closest('.carousel')) {
      var paused = Carousel.getOrCreateInstance(pauser.closest('.carousel'));
      paused.setStopped(!paused.stopped);
    }

    var slide = event.target.closest('[data-bs-slide],[data-bs-slide-to]');
    if (slide) {
      var element = targetOf(slide) || slide.closest('.carousel');
      if (element) {
        event.preventDefault();
        var carousel = Carousel.getOrCreateInstance(element);
        if (slide.hasAttribute('data-bs-slide-to')) carousel.to(Number(slide.getAttribute('data-bs-slide-to')));
        else if (slide.getAttribute('data-bs-slide') === 'next') carousel.next();
        else carousel.prev();
      }
    }

    if (event.target.classList && event.target.classList.contains('modal')) {
      Modal.getOrCreateInstance(event.target).hide();
    }
  });

  document.addEventListener('keydown', function (event) {
    var layer = openLayers[openLayers.length - 1];
    if (event.key === 'Escape') {
      closeDropdowns();
      if (layer) layer.hide();
      return;
    }
    if (event.key !== 'Tab' || !layer) return;
    var items = Array.prototype.filter.call(layer.element.querySelectorAll(FOCUSABLE), function (node) {
      return node.offsetParent !== null;
    });
    if (!items.length) return;
    var first = items[0];
    var last = items[items.length - 1];
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
  });

  function start() {
    document.querySelectorAll('.carousel[data-bs-ride="carousel"]').forEach(function (element) {
      Carousel.getOrCreateInstance(element);
    });
    document.querySelectorAll('.toast.show').forEach(function (element) {
      window.setTimeout(function () { element.classList.remove('show'); }, 6000);
    });
  }

  window.bootstrap = {
    Modal: Modal, Offcanvas: Offcanvas, Collapse: Collapse, Dropdown: Dropdown, Carousel: Carousel, Toast: Toast
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
