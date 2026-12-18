// api.js — fetch wrapper for the review API.
import { showToast } from './ui.js';

// Contract: apiCall NEVER rejects. It resolves to the parsed JSON response
// on success, or null on any failure (network error, non-2xx status, or a
// body that isn't JSON). Callers must check for null instead of attaching
// .catch handlers — a .catch on an apiCall promise is dead code.
//
// callOpts: { silent: true } skips the error toast (for best-effort calls
// where the caller already owns the failure UX — e.g. the sync cancel, which
// sets an optimistic state and must not pop a red toast when the request
// itself fails). The call still resolves to null on failure.
export async function apiCall(url, method, body, callOpts) {
  try {
    var opts = {
      method: method,
    };
    // Only declare a JSON request for methods that carry one — a
    // Content-Type: application/json header on a bodyless GET is
    // meaningless and can trigger CORS preflights on cross-origin
    // setups. Non-GET methods keep the header even when bodyless
    // (Flask's request.get_json() keys off it).
    if (method !== 'GET' && method !== 'HEAD') {
      opts.headers = { 'Content-Type': 'application/json' };
    }
    if (body !== undefined && body !== null) {
      opts.body = JSON.stringify(body);
    }
    var res = await fetch(url, opts);
    if (!res.ok) {
      // Surface the server's actionable message (e.g. apply-guard rejections
      // like "Regenerate the proposal first") instead of a bare "HTTP 409".
      var msg = 'HTTP ' + res.status;
      try {
        var errBody = await res.json();
        if (errBody && errBody.sync_message) msg = errBody.sync_message;
        else if (errBody && errBody.error) msg = errBody.error;
      } catch (e2) {
        /* non-JSON error body */
      }
      throw new Error(msg);
    }
    return await res.json();
  } catch (e) {
    if (!(callOpts && callOpts.silent)) showToast('Error: ' + e.message, 'error');
    return null;
  }
}