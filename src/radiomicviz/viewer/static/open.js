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
      menu.open = false;
      summary.focus();
    }
  });
  summary.addEventListener("click", event => {
    if (pending) event.preventDefault();
  });
  menu.addEventListener("click", async event => {
    const action = event.target.closest("[data-pick]");
    if (!action || pending) return;
    menu.open = false;
    summary.focus();
    pending = true;
    summary.setAttribute("aria-disabled", "true");
    status.textContent = "Choose in the file dialog on the viewer computer.";
    try {
      const response = await viewerFetch("/api/open/" + action.dataset.pick, {method: "POST"});
      const data = await response.json();
      if (!response.ok) throw new Error(data.message || "Could not open the selection.");
      if (data.opened) {
        window.location.replace("/");
        return;
      }
      if (data.added) {
        document.dispatchEvent(new CustomEvent("viewer-layers-added", {detail: data.added}));
      }
      status.textContent = "";
    } catch (error) {
      status.textContent = error.message;
    } finally {
      pending = false;
      summary.removeAttribute("aria-disabled");
    }
  });
})();
