"""Shared browser-side guard helpers used by standalone and shared browser sessions."""

from __future__ import annotations

from urllib.parse import urlsplit

# Defense-in-depth browser-side submit guard: blocks native form submit,
# JS form.submit(), and requestSubmit() unless explicitly armed by SubmitController.
SUBMIT_GUARD_INIT_SCRIPT = r"""
(() => {
  window.__applyAgentSubmitArmed = false;
  window.__applyAgentHumanInput = false;
  window.__applyAgentBlockedSubmitCount = 0;

  const submissionAllowed = () =>
    window.__applyAgentSubmitArmed === true || window.__applyAgentHumanInput === true;

  const origSubmit = HTMLFormElement.prototype.submit;
  HTMLFormElement.prototype.submit = function () {
    if (submissionAllowed()) {
      return origSubmit.apply(this, arguments);
    }
    window.__applyAgentBlockedSubmitCount += 1;
    return undefined;
  };

  if (typeof HTMLFormElement.prototype.requestSubmit === 'function') {
    const origRequestSubmit = HTMLFormElement.prototype.requestSubmit;
    HTMLFormElement.prototype.requestSubmit = function () {
      if (submissionAllowed()) {
        return origRequestSubmit.apply(this, arguments);
      }
      window.__applyAgentBlockedSubmitCount += 1;
      return undefined;
    };
  }

  document.addEventListener('submit', function (event) {
    if (!submissionAllowed()) {
      event.preventDefault();
      event.stopImmediatePropagation();
      window.__applyAgentBlockedSubmitCount += 1;
    }
  }, true);
})();
"""


def strip_url_query(url: str) -> str:
    """Remove query string and fragment before recording blocked URLs."""
    parsed = urlsplit(url)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    return parsed.scheme or "<invalid>"
