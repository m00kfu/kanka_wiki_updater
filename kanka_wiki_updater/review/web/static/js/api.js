// api.js — fetch wrapper for the review API.
import { showToast } from './ui.js';

export async function apiCall(url, method, body) {
  try {
    var opts = {
      method: method,
      headers: { 'Content-Type': 'application/json' },
    };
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
    showToast('Error: ' + e.message, 'error');
    return null;
  }
}