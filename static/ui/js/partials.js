/*
 * Partial page updates with the Fetch API.
 *
 * Elements declare behaviour with hx-* attributes:
 *   hx-get / hx-post  request URL
 *   hx-target         CSS selector, "this" or "closest <selector>" (default: the element)
 *   hx-swap           innerHTML (default) | outerHTML | none
 *   hx-select         take only this part of the response
 *   hx-include        also send the fields of "closest form" or a selector
 *   hx-trigger        "load", "<event> [changed] [delay:300ms] [from:body|window]", comma separated
 *   hx-indicator      element that receives .htmx-request while loading
 *   hx-push-url       "true" to update the address bar
 * Response headers HX-Redirect and HX-Trigger, and hx-swap-oob fragments, are honoured.
 * Lifecycle events are dispatched as htmx:* for page scripts.
 */
(function () {
  'use strict';

  var TIMEOUT_MS = 20000;
  var bound = new WeakSet();
  var pending = new WeakMap();

  function csrfToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.content : '';
  }

  function emit(target, name, detail) {
    var event = new CustomEvent(name, { bubbles: true, cancelable: true, detail: detail || {} });
    var node = target && target.isConnected ? target : document.body;
    return node.dispatchEvent(event);
  }

  function resolveTarget(element) {
    var spec = element.getAttribute('hx-target');
    if (!spec || spec === 'this') return element;
    if (spec.indexOf('closest ') === 0) return element.closest(spec.slice(8));
    return document.querySelector(spec);
  }

  function appendFields(params, source) {
    if (!source) return;
    if (source.tagName === 'FORM') {
      new FormData(source).forEach(function (value, key) {
        if (typeof value === 'string') params.append(key, value);
      });
      return;
    }
    var fields = source.matches('input,select,textarea')
      ? [source]
      : Array.prototype.slice.call(source.querySelectorAll('input,select,textarea'));
    fields.forEach(function (field) {
      if (!field.name || field.disabled) return;
      if ((field.type === 'checkbox' || field.type === 'radio') && !field.checked) return;
      params.set(field.name, field.value);
    });
  }

  function collectParams(element, method, submitter) {
    var params = new URLSearchParams();
    var form = element.closest('form');
    if (element.tagName === 'FORM') {
      appendFields(params, element);
    } else if (method !== 'GET' && form) {
      appendFields(params, form);
    }
    var include = element.getAttribute('hx-include');
    if (include) {
      if (include === 'closest form') {
        if (form && element.tagName !== 'FORM' && method === 'GET') appendFields(params, form);
      } else {
        document.querySelectorAll(include).forEach(function (node) { appendFields(params, node); });
      }
    }
    if (element.name && element.tagName !== 'FORM') params.set(element.name, element.value);
    if (submitter && submitter.name) params.set(submitter.name, submitter.value);
    return params;
  }

  function parseResponse(text) {
    if (/^\s*<(!doctype|html)/i.test(text)) {
      return new DOMParser().parseFromString(text, 'text/html').body;
    }
    var template = document.createElement('template');
    template.innerHTML = text;
    return template.content;
  }

  /*
   * Scripts inserted as HTML do not run. The server's own are re-created with this page's nonce.
   * "The server's own" means it carries the nonce of the response that delivered it, which stored
   * content (a description, an FAQ answer) cannot know.
   */
  function runScripts(nodes, responseNonce) {
    var nonceMeta = document.querySelector('meta[name="csp-nonce"]');
    if (!nonceMeta || !responseNonce) return;
    var scripts = [];
    nodes.forEach(function (node) {
      if (node.tagName === 'SCRIPT') scripts.push(node);
      else scripts = scripts.concat(Array.prototype.slice.call(node.querySelectorAll('script')));
    });
    scripts.forEach(function (old) {
      if (old.type && old.type !== 'text/javascript' && old.type !== 'module') return;
      if ((old.nonce || old.getAttribute('nonce')) !== responseNonce) return;
      var script = document.createElement('script');
      if (old.src) script.src = old.src;
      script.textContent = old.textContent;
      script.nonce = nonceMeta.content;
      old.replaceWith(script);
    });
  }

  function nonceOf(response) {
    var match = /'nonce-([^']+)'/.exec(response.headers.get('Content-Security-Policy') || '');
    return match ? match[1] : '';
  }

  function insert(target, nodes, mode) {
    var children = Array.prototype.slice.call(nodes);
    if (mode === 'outerHTML') {
      var parent = target.parentNode;
      children.forEach(function (child) { parent.insertBefore(child, target); });
      target.remove();
    } else {
      target.replaceChildren.apply(target, children);
    }
    return children.filter(function (child) { return child.nodeType === 1; });
  }

  function swapContent(element, target, text, responseNonce) {
    var content = parseResponse(text);

    var outOfBand = Array.prototype.slice.call(content.querySelectorAll('[hx-swap-oob]'));
    var swapped = [];
    outOfBand.forEach(function (node) {
      var spec = node.getAttribute('hx-swap-oob').split(':');
      var mode = spec[0] === 'innerHTML' ? 'innerHTML' : 'outerHTML';
      var destination = spec[1] ? document.querySelector(spec[1]) : node.id && document.getElementById(node.id);
      node.removeAttribute('hx-swap-oob');
      node.remove();
      if (destination) {
        swapped = swapped.concat(insert(destination, mode === 'innerHTML' ? node.childNodes : [node], mode));
      }
    });

    var mode = (element.getAttribute('hx-swap') || 'innerHTML').split(' ')[0];
    var main = [];
    if (mode !== 'none' && target) {
      var select = element.getAttribute('hx-select');
      var nodes = content.childNodes;
      if (select) {
        var found = content.querySelector(select);
        nodes = found ? [found] : [];
      }
      if (!select || nodes.length) main = insert(target, nodes, mode);
    }

    var finalTarget = target && target.isConnected ? target : main[0] || target;
    var added = main.concat(swapped);
    added.forEach(function (node) { if (node.tagName !== 'SCRIPT') process(node); });
    runScripts(added, responseNonce);
    emit(finalTarget, 'htmx:afterSwap', { elt: element, target: finalTarget });
    window.setTimeout(function () {
      emit(finalTarget, 'htmx:afterSettle', { elt: element, target: finalTarget });
    }, 20);
  }

  function fireServerEvents(element, header) {
    if (!header) return;
    var events = {};
    if (header.trim().charAt(0) === '{') {
      try { events = JSON.parse(header); } catch (error) { return; }
    } else {
      header.split(',').forEach(function (name) { events[name.trim()] = {}; });
    }
    Object.keys(events).forEach(function (name) {
      var value = events[name];
      emit(element, name, value && typeof value === 'object' ? value : { value: value });
    });
  }

  function request(element, method, url, options) {
    options = options || {};
    var running = pending.get(element);
    if (running) {
      if (method !== 'GET') return Promise.resolve();
      running.abort();
    }
    var target = options.target || resolveTarget(element);
    var params = collectParams(element, method, options.submitter);
    var headers = { 'HX-Request': 'true', 'HX-Current-URL': window.location.href };
    if (method !== 'GET') headers['X-CSRFToken'] = csrfToken();
    var detail = { elt: element, target: target, headers: headers, parameters: params, path: url };
    emit(element, 'htmx:configRequest', detail);
    if (!emit(element, 'htmx:beforeRequest', detail)) return Promise.resolve();

    var requestUrl = new URL(url, window.location.href);
    if (requestUrl.origin !== window.location.origin) return Promise.resolve();
    var body;
    if (method === 'GET') {
      params.forEach(function (value, key) { requestUrl.searchParams.set(key, value); });
    } else {
      body = params;
    }

    var indicatorSelector = element.getAttribute('hx-indicator');
    var indicators = [element].concat(
      indicatorSelector ? Array.prototype.slice.call(document.querySelectorAll(indicatorSelector)) : []
    );
    indicators.forEach(function (node) { node.classList.add('htmx-request'); });
    if (options.submitter) options.submitter.disabled = true;

    var controller = new AbortController();
    var timedOut = false;
    var timer = window.setTimeout(function () { timedOut = true; controller.abort(); }, TIMEOUT_MS);
    pending.set(element, controller);
    var result = { elt: element, target: target, successful: false };

    return fetch(requestUrl, {
      method: method, headers: headers, body: body, credentials: 'same-origin', signal: controller.signal
    }).then(function (response) {
      result.xhr = {
        status: response.status,
        getResponseHeader: function (name) { return response.headers.get(name); }
      };
      var redirect = response.headers.get('HX-Redirect');
      if (redirect) { window.location.assign(redirect); result.successful = true; return null; }
      return response.text().then(function (text) {
        if (!response.ok) { emit(element, 'htmx:responseError', result); return; }
        result.successful = true;
        result.serverResponse = text;
        var swapDetail = { elt: element, target: target, xhr: result.xhr, serverResponse: text };
        if (emit(target, 'htmx:beforeSwap', swapDetail)) swapContent(element, target, text, nonceOf(response));
        if (element.getAttribute('hx-push-url') === 'true') {
          window.history.pushState({ partial: true }, '', requestUrl);
        }
        fireServerEvents(element, response.headers.get('HX-Trigger'));
      });
    }).catch(function (error) {
      if (timedOut) emit(element, 'htmx:timeout', result);
      else if (error.name !== 'AbortError') emit(element, 'htmx:sendError', result);
    }).finally(function () {
      window.clearTimeout(timer);
      if (pending.get(element) === controller) pending.delete(element);
      indicators.forEach(function (node) { node.classList.remove('htmx-request'); });
      if (options.submitter) options.submitter.disabled = false;
      emit(element, 'htmx:afterRequest', result);
    });
  }

  function parseTriggers(element) {
    var spec = element.getAttribute('hx-trigger');
    if (!spec) {
      var tag = element.tagName;
      var type = tag === 'FORM' ? 'submit' : /^(INPUT|SELECT|TEXTAREA)$/.test(tag) ? 'change' : 'click';
      return [{ event: type }];
    }
    return spec.split(',').map(function (part) {
      var words = part.trim().split(/\s+/);
      var trigger = { event: words.shift(), delay: 0 };
      words.forEach(function (word) {
        if (word === 'changed') trigger.changed = true;
        else if (word.indexOf('delay:') === 0) trigger.delay = parseInt(word.slice(6), 10) || 0;
        else if (word.indexOf('from:') === 0) trigger.from = word.slice(5);
      });
      return trigger;
    });
  }

  function bind(element) {
    if (bound.has(element)) return;
    var method = element.hasAttribute('hx-post') ? 'POST' : 'GET';
    var attribute = method === 'POST' ? 'hx-post' : 'hx-get';
    if (!element.hasAttribute(attribute)) return;
    bound.add(element);

    parseTriggers(element).forEach(function (trigger) {
      var timer;
      var lastValue = element.value;
      var source = trigger.from === 'window' ? window : trigger.from === 'body' ? document.body : element;

      function go(event) {
        if (!element.isConnected) { source.removeEventListener(trigger.event, handler); return; }
        if (trigger.changed) {
          if (element.value === lastValue) return;
          lastValue = element.value;
        }
        var submitter = event && event.submitter;
        window.clearTimeout(timer);
        timer = window.setTimeout(function () {
          request(element, method, element.getAttribute(attribute), { submitter: submitter });
        }, trigger.delay || 0);
      }

      function handler(event) {
        if (source === element && (event.type === 'submit' || event.type === 'click')) {
          if (event.defaultPrevented) return;
          event.preventDefault();
        }
        go(event);
      }

      if (trigger.event === 'load') go(null);
      else source.addEventListener(trigger.event, handler);
    });
  }

  function process(root) {
    if (!root || !root.querySelectorAll) return;
    if (root.matches && root.matches('[hx-get],[hx-post]')) bind(root);
    root.querySelectorAll('[hx-get],[hx-post]').forEach(bind);
  }

  window.htmx = {
    process: process,
    trigger: function (element, name, detail) {
      var node = typeof element === 'string' ? document.querySelector(element) : element;
      if (!node) return;
      if (name === 'submit' && node.tagName === 'FORM') node.requestSubmit();
      else emit(node, name, detail);
    },
    ajax: function (method, url, options) {
      var target = typeof options.target === 'string' ? document.querySelector(options.target) : options.target;
      if (!target) return Promise.resolve();
      var proxy = document.createElement('div');
      proxy.hidden = true;
      proxy.setAttribute('hx-swap', options.swap || 'innerHTML');
      document.body.appendChild(proxy);
      return request(proxy, method.toUpperCase(), url, { target: target }).finally(function () { proxy.remove(); });
    }
  };

  window.addEventListener('popstate', function (event) {
    if (event.state && event.state.partial) window.location.reload();
  });

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { process(document.body); });
  } else {
    process(document.body);
  }
})();
