"use strict";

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
