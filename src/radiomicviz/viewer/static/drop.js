"use strict";

// Files dropped on the page. A browser gives a page what is in a file and not where the file is, so the viewer gets a
// copy of it, and opens that like a file from the File menu (open.js).
(() => {
  const zones = document.getElementById("drop-zones");
  if (!zones) return;
  const targets = Array.from(zones.querySelectorAll("[data-drop]"));
  const single = {image: "Drop one file at a time to open it as the background.",
    compare: "Drop one file at a time to compare it with the background."};
  const progress = document.getElementById("drop-progress");
  const [text, bar, stop] = ["span", "progress", "button"].map(name => progress.querySelector(name));
  const blind = document.body.dataset.blind === "true";

  const hasFiles = event => event.dataTransfer?.types.includes("Files");
  const isOpen = () => zones.matches(":popover-open");

  function targetAt(event) {
    // With one thing to open, there is no choice to make, and the whole window will do.
    const shown = targets.filter(target => !target.hidden);
    return shown.length === 1 ? shown[0] : event.target.closest?.("[data-drop]") || null;
  }

  function show() {
    if (isOpen()) return;
    // What the File menu cannot do now, a drop cannot do either.
    for (const target of targets) {
      target.hidden = document.querySelector(`[data-pick="${target.dataset.drop}"]`).disabled;
    }
    const count = targets.filter(target => !target.hidden).length;
    if (!count) return;
    zones.querySelector("h2").textContent = count === 1 ? "Drop to open" : "Drop to open as…";
    for (const popup of document.querySelectorAll("[popover]:popover-open")) popup.hidePopover();
    zones.showPopover();
  }

  function mark(target) {
    for (const other of targets) other.classList.toggle("is-target", other === target);
  }

  // Over the window, a drag says so many times a second. This is for one that ends without a word.
  let silence;

  function hide() {
    clearTimeout(silence);
    mark(null);
    if (isOpen()) zones.hidePopover();
  }

  // These come after the listeners of frames.js on the same window, which refuse every file.
  for (const type of ["dragenter", "dragover"]) {
    window.addEventListener(type, event => {
      if (!hasFiles(event)) return;
      show();
      if (!isOpen()) return;
      clearTimeout(silence);
      silence = setTimeout(hide, 1000);
      const target = targetAt(event);
      mark(target);
      if (target) event.dataTransfer.dropEffect = "copy";
    }, true);
  }
  window.addEventListener("dragleave", event => {
    if (!event.relatedTarget) hide();
  }, true);
  window.addEventListener("drop", event => {
    if (!isOpen() || !hasFiles(event)) return;
    const role = targetAt(event)?.dataset.drop;
    hide();
    if (!role) return;
    const folder = Array.from(event.dataTransfer.items).some(item => item.webkitGetAsEntry?.()?.isDirectory);
    const files = Array.from(event.dataTransfer.files);
    document.dispatchEvent(new CustomEvent("viewer-dropped", {detail: {role, copy: () => {
      if (folder) throw new Error("Drop files, not a folder. File → Add folder… opens a folder of maps.");
      if (!files.length || files.some(file => !/\.(nii|nii\.gz|nrrd)$/i.test(file.name))) {
        throw new Error("Drop .nii, .nii.gz or .nrrd files. Compute results open from the File menu.");
      }
      if (files.length > 1 && single[role]) throw new Error(single[role]);
      return copy(files);
    }}}));
  }, true);

  async function copy(files) {
    // The words by which the viewer knows the copies, or null if the user stopped.
    const cancel = new AbortController(), copies = [];
    const total = files.reduce((sum, file) => sum + file.size, 0);
    let done = 0;
    const escape = event => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopPropagation();
      cancel.abort();
    };
    // Also a file that has arrived without the page knowing it yet, and also when the page goes away.
    const forget = options => ({...options, method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify(copies.length ? {copies} : {})});
    const leave = () => fetch("/api/open/forget", forget({keepalive: true}));
    stop.onclick = () => cancel.abort();
    window.addEventListener("keydown", escape, true);
    window.addEventListener("pagehide", leave);
    // Most copies take no time worth a message.
    const later = setTimeout(() => progress.showPopover(), 250);
    try {
      for (const [index, file] of files.entries()) {
        const number = files.length > 1 ? ` (${index + 1} of ${files.length})` : "";
        text.textContent = `Copying ${blind ? "the file" : file.name}${number}…`;
        bar.value = total ? done / total : 0;
        const word = Array.from(crypto.getRandomValues(new Uint32Array(4)), part => part.toString(36)).join("-");
        copies.push(word);
        await send(file, word, cancel.signal, sent => { bar.value = total ? (done + sent) / total : 0; });
        done += file.size;
      }
      return {copies};
    } catch (error) {
      // This also says so if another tab has opened something else in the meantime (viewerFetch).
      await viewerFetch("/api/open/forget", forget());
      if (cancel.signal.aborted) return null;
      throw error;
    } finally {
      clearTimeout(later);
      window.removeEventListener("keydown", escape, true);
      window.removeEventListener("pagehide", leave);
      if (progress.matches(":popover-open")) progress.hidePopover();
    }
  }

  function send(file, word, signal, progressed) {
    // fetch() does not say how much of a file it has sent.
    return new Promise((resolve, reject) => {
      const request = new XMLHttpRequest();
      const failed = () => reject(new Error("The file could not be copied. Open it from the File menu instead."));
      request.open("POST", "/api/open/drop");
      request.responseType = "json";
      request.setRequestHeader("X-RadiomicsViz-Study", document.body.dataset.study);
      request.setRequestHeader("X-RadiomicsViz-File-Name", encodeURIComponent(file.name.toWellFormed?.() ?? file.name));
      request.setRequestHeader("X-RadiomicsViz-Copy", word);
      request.upload.addEventListener("progress", event => progressed(event.loaded));
      request.addEventListener("load", () => {
        if (request.status === 200) resolve();
        else if (request.response?.message) reject(new Error(request.response.message));
        else failed();
      });
      request.addEventListener("error", failed);
      request.addEventListener("abort", failed);
      signal.addEventListener("abort", () => request.abort());
      if (signal.aborted) failed();
      else request.send(file);
    });
  }
})();
