/** Fetch wrapper for /api/v1: CSRF, one error shape, session expiry and offline handling. */

export class ApiError extends Error {
  constructor(message, { status = 0, code = 'error', fields = null } = {}) {
    super(message);
    this.status = status;
    this.code = code;
    this.fields = fields;
  }
}

export function csrfToken() {
  const meta = document.querySelector('meta[name="csrf-token"]');
  return meta ? meta.content : '';
}

export async function api(url, { method = 'GET', body = null, signal } = {}) {
  const headers = { Accept: 'application/json' };
  if (method !== 'GET') headers['X-CSRFToken'] = csrfToken();
  let payload = body;
  if (body && !(body instanceof FormData)) {
    headers['Content-Type'] = 'application/json';
    payload = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(url, { method, headers, body: payload, signal, credentials: 'same-origin' });
  } catch (error) {
    if (error.name === 'AbortError') throw error;
    throw new ApiError('The network is unavailable. Check your connection and try again.', { code: 'offline' });
  }
  if (response.status === 204) return null;
  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }
  if (response.ok) return data;
  const error = (data && data.error) || {};
  if (error.code === 'not_authenticated') {
    window.location.assign(`/accounts/login/?next=${encodeURIComponent(window.location.pathname)}`);
  }
  let message = error.message;
  if (response.status === 429) message = 'Too many requests. Wait a minute and try again.';
  if (!message) {
    message = response.status >= 500
      ? 'Something went wrong on our side. Nothing was confirmed; check the history before retrying.'
      : 'The request could not be completed.';
  }
  throw new ApiError(message, { status: response.status, code: error.code, fields: error.fields });
}
