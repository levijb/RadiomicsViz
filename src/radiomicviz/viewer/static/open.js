"use strict";

(() => {
  const menu = document.getElementById("viewer-file");
  const summary = menu.querySelector("summary");
  const status = document.getElementById("file-status");
  let pending = false;

  document.addEventListener("click", event => {
    if (!menu.contains(event.target)) menu.open = false;
  });
  menu.addEventListener("keydown", event => {
    if (event.key === "Escape" && menu.open) {
      // The key has done its work. It is not also the one that shows all views again (shortcuts.js).
      event.preventDefault();
      menu.open = false;
      summary.focus();
    }
  });
  summary.addEventListener("click", event => {
    if (pending) event.preventDefault();
  });
  document.addEventListener("click", event => {
    const action = event.target.closest("[data-pick]");
    if (!action || action.disabled) return;
    if (menu.contains(action)) summary.focus();
    action.closest("[popover]")?.hidePopover();
    open(action.dataset.pick);
  });
  document.addEventListener("viewer-background", event => open("background", {id: event.detail}));
  document.addEventListener("viewer-dropped", event => open(event.detail.role, event.detail.copy));

  async function open(role, body) {
    // `body` can be a function that gets it, or null if the user stopped. The files that it copies are opened then.
    if (pending) return;
    menu.open = false;
    pending = true;
    const restoreFocus = keepFocus();
    setViewerDialogOpen(true);
    summary.setAttribute("aria-disabled", "true");
    setViewerNotice(status, body || role === "clear" ? "" : "Select a file/folder in file explorer");
    try {
      if (typeof body === "function") {
        body = await body();
        if (!body) return;
        setViewerNotice(status, "Opening…");
      }
      const options = {method: "POST"};
      if (body) {
        options.headers = {"Content-Type": "application/json"};
        options.body = JSON.stringify(body);
      }
      const response = await viewerFetch("/api/open/" + role, options);
      const data = await response.json();
      if (!response.ok) throw new Error(data.message || "Could not open the selection.");
      if (data.opened) {
        if (role === "clear") {
          const workspace = sessionStorage.getItem("rvz-manual-active");
          if (workspace) sessionStorage.removeItem("rvz-manual-" + workspace);
          sessionStorage.removeItem("rvz-manual-active");
        } else {
          setViewerNotice(status, "");
          setViewerLoading(true);
        }
        window.location.replace("/");
        return;
      }
      if (data.added) {
        document.dispatchEvent(new CustomEvent("viewer-layers-added", {detail: data}));
      }
      setViewerNotice(status, data.message || "", data.severity);
    } catch (error) {
      setViewerNotice(status, error.message, "error");
    } finally {
      setViewerDialogOpen(false);
      restoreFocus();
      document.dispatchEvent(new Event("viewer-dialog-finished"));
      pending = false;
      summary.removeAttribute("aria-disabled");
    }
  }
})();
