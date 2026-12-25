"use strict";

// Every page loads this script first: without one of the others it looks right but does not react.
// Browser extensions and antivirus software may add scripts of their own, which the page refuses.
addEventListener("error", event => {
  const own = event.target.src?.startsWith(location.origin + "/static/");
  if (!own || document.querySelector(".load-error")) return;
  const notice = document.createElement("p");
  notice.className = "load-error";
  notice.setAttribute("role", "alert");
  notice.textContent = "Part of the viewer did not load. Reload the page.";
  document.body.append(notice);
}, true);

const viewerFetch = (() => {
  const study = document.body.dataset.study;
  if (!study) return (url, options) => fetch(url, options);

  const studyHeader = "X-RadiomicsViz-Study";
  const pending = new AbortController();
  return async (url, options) => {
    const headers = new Headers(options?.headers);
    headers.set(studyHeader, study);
    const response = await fetch(url, {
      ...options,
      headers,
      signal: pending.signal.aborted ? options?.signal
        : AbortSignal.any([pending.signal, ...(options?.signal ? [options.signal] : [])]),
    });
    if (response.status === 409 && response.headers.get(studyHeader) === "stale") {
      const {message} = await response.json();
      pending.abort();
      setViewerNotice(document.getElementById("study-status"), message, "warning");
      document.getElementById("file-status").hidden = true;
      document.dispatchEvent(new Event("viewer-study-stale"));
      throw new Error(message);
    }
    return response;
  };
})();
