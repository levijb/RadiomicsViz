"use strict";

(() => {
  const sidebar = document.getElementById("results-sidebar");
  const toggle = document.getElementById("results-sidebar-toggle");
  const separator = document.getElementById("results-sidebar-resizer");
  const layout = sidebar.parentElement;
  const widthProperty = "--sidebar-preferred-width";
  const storageKey = "rvz-sidebar-width";
  const saved = Number(sessionStorage.getItem(storageKey));
  let drag;

  function limits() {
    const {minWidth, maxWidth} = getComputedStyle(sidebar);
    return {min: parseFloat(minWidth), max: parseFloat(maxWidth)};
  }

  function updateSeparator() {
    if (!sidebar.hidden) {
      const {min, max} = limits();
      const width = Math.round(sidebar.getBoundingClientRect().width);
      separator.setAttribute("aria-valuemin", String(Math.round(min)));
      separator.setAttribute("aria-valuemax", String(Math.round(max)));
      separator.setAttribute("aria-valuenow", String(width));
      separator.setAttribute("aria-valuetext", width + " pixels");
    }
    repositionViewerPopup();
  }

  function setWidth(width, {min, max}) {
    const bounded = Math.min(max, Math.max(min, Math.round(width)));
    layout.style.setProperty(widthProperty, bounded + "px");
    return bounded;
  }

  if (Number.isFinite(saved) && saved > 0) layout.style.setProperty(widthProperty, saved + "px");
  new ResizeObserver(updateSeparator).observe(sidebar);
  window.addEventListener("resize", updateSeparator);

  toggle.addEventListener("click", () => {
    sidebar.hidden = !sidebar.hidden;
    separator.hidden = sidebar.hidden;
    const label = sidebar.hidden ? "Show sidebar" : "Hide sidebar";
    toggle.setAttribute("aria-expanded", String(!sidebar.hidden));
    toggle.setAttribute("aria-label", label);
    toggle.title = label;
    toggle.textContent = sidebar.hidden ? "›" : "‹";
  });

  separator.addEventListener("pointerdown", event => {
    if (drag || !event.isPrimary || event.button !== 0) return;
    event.preventDefault();
    separator.focus({preventScroll: true});
    separator.setPointerCapture(event.pointerId);
    drag = {id: event.pointerId, start: event.clientX, width: sidebar.getBoundingClientRect().width};
    layout.classList.add("sidebar-resizing");
  });

  separator.addEventListener("pointermove", event => {
    if (event.pointerId !== drag?.id) return;
    drag.current = setWidth(drag.width + event.clientX - drag.start, limits());
  });

  function finishDrag(event) {
    if (event.pointerId !== drag?.id) return;
    if (drag.current !== undefined) sessionStorage.setItem(storageKey, String(drag.current));
    drag = null;
    layout.classList.remove("sidebar-resizing");
  }

  separator.addEventListener("pointerup", finishDrag);
  separator.addEventListener("pointercancel", finishDrag);
  separator.addEventListener("lostpointercapture", finishDrag);

  separator.addEventListener("dblclick", () => {
    layout.style.removeProperty(widthProperty);
    sessionStorage.removeItem(storageKey);
  });

  separator.addEventListener("keydown", event => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const range = limits();
    const current = sidebar.getBoundingClientRect().width;
    const width = {ArrowLeft: current - 16, ArrowRight: current + 16, Home: range.min, End: range.max}[event.key];
    sessionStorage.setItem(storageKey, String(setWidth(width, range)));
  });
})();

let shownViewerPopup;

function bindViewerPopup(trigger, popup, activeChoice = () => null, anchor = trigger) {
  const choices = () => [...popup.querySelectorAll("button:not(:disabled), input:not(:disabled)")];
  let focusOnOpen;
  trigger.setAttribute("aria-expanded", "false");
  trigger.setAttribute("aria-controls", popup.id);

  function position() {
    const rect = anchor.getBoundingClientRect();
    const gap = 4;
    const below = window.innerHeight - rect.bottom - gap * 2;
    const above = rect.top - gap * 2;
    const openBelow = below >= 192 || below >= above;
    const width = Math.min(Math.max(rect.width, 144), window.innerWidth - gap * 2);
    popup.style.width = width + "px";
    popup.style.left = Math.max(gap, Math.min(rect.left, window.innerWidth - width - gap)) + "px";
    popup.style.top = openBelow ? rect.bottom + gap + "px" : "auto";
    popup.style.bottom = openBelow ? "auto" : window.innerHeight - rect.top + gap + "px";
    popup.style.setProperty("--popup-room", Math.max(0, openBelow ? below : above) + "px");
  }

  function focus(choice) {
    if (!choice) return;
    choice.focus({preventScroll: true});
    const item = choice.getBoundingClientRect(), menu = popup.getBoundingClientRect();
    if (item.top < menu.top + 4) popup.scrollTop += item.top - menu.top - 4;
    else if (item.bottom > menu.bottom - 4) popup.scrollTop += item.bottom - menu.bottom + 4;
  }

  popup.addEventListener("beforetoggle", event => {
    if (event.newState === "open") position();
  });
  popup.addEventListener("toggle", event => {
    const open = event.newState === "open";
    trigger.setAttribute("aria-expanded", String(open));
    if (open) {
      shownViewerPopup = {popup, anchor, position};
      focus(focusOnOpen || activeChoice() || choices()[0]);
      focusOnOpen = null;
    } else if (shownViewerPopup?.popup === popup) {
      shownViewerPopup = null;
    }
  });

  function navigate(event) {
    if (event.key === "Enter" && event.target.type === "checkbox") {
      event.preventDefault();
      event.target.click();
      return;
    }
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
    const items = choices();
    if (!items.length) return;
    event.preventDefault();
    if (!popup.matches(":popover-open")) {
      focusOnOpen = event.key === "End" ? items.at(-1) : event.key === "Home" ? items[0] : activeChoice();
      popup.showPopover({source: trigger});
      return;
    }
    const index = items.indexOf(document.activeElement);
    const next = {Home: 0, End: items.length - 1, ArrowDown: Math.min(index + 1, items.length - 1),
      ArrowUp: index < 0 ? items.length - 1 : Math.max(index - 1, 0)}[event.key];
    focus(items[next]);
  }
  trigger.addEventListener("keydown", navigate);
  popup.addEventListener("keydown", navigate);
}

function repositionViewerPopup() {
  const shown = shownViewerPopup;
  if (!shown?.popup.isConnected || !shown.popup.matches(":popover-open")) return;
  const rect = shown.anchor.getBoundingClientRect();
  const sidebar = shown.anchor.closest("#results-sidebar")?.getBoundingClientRect();
  if (sidebar && (!sidebar.height || rect.bottom < sidebar.top || rect.top > sidebar.bottom)) shown.popup.hidePopover();
  else shown.position();
}

window.addEventListener("resize", repositionViewerPopup);
document.addEventListener("scroll", event => {
  if (event.target.contains?.(shownViewerPopup?.anchor || null)) repositionViewerPopup();
}, true);

const viewerNotices = (() => {
  const slot = document.querySelector(".toolbar-notifications");
  const tray = document.getElementById("viewer-notices");
  const fold = document.getElementById("viewer-notices-fold");
  // Warnings and errors shown when the user folded the notices. A different one unfolds them.
  let folded = null;

  const warnings = () => Array.from(tray.querySelectorAll(".workspace-status[data-severity]"),
    notice => notice.textContent).filter(Boolean);

  function update() {
    if (folded && warnings().some(text => !folded.includes(text))) folded = null;
    slot.classList.remove("is-overflowing", "is-folded");
    fold.hidden = true;
    // The header has one notice line. Anything taller hangs over the image and can be folded away.
    const overflowing = tray.offsetHeight > slot.clientHeight * 1.5;
    fold.hidden = !overflowing;
    slot.classList.toggle("is-overflowing", overflowing);
    slot.classList.toggle("is-folded", overflowing && Boolean(folded));
    const label = folded ? "Show all notices" : "Fold notices to one line";
    fold.textContent = folded ? "▾" : "▴";
    fold.title = label;
    fold.setAttribute("aria-label", label);
    fold.setAttribute("aria-expanded", String(!folded));
  }

  fold.addEventListener("click", () => {
    folded = folded ? null : warnings();
    update();
  });
  // Notice text arrives through setViewerNotice. The space for it changes with the window.
  const resized = new ResizeObserver(update);
  resized.observe(slot.closest(".topbar"));
  return {update};
})();

// Controls that open a file dialog. They are disabled while one is open, because the server shows one at a time.
const viewerPickers = "[data-pick], #manual-background, #manual-map-add, #manual-map-shortcut";
let viewerDialogOpen = false;
// A viewer that other computers can reach opens no dialogs, and keeps the files that it started with.
const viewerDialogsOff = document.body.dataset.dialogs === "off";
if (viewerDialogsOff) for (const control of document.querySelectorAll(viewerPickers)) control.disabled = true;

function setControlAvailable(control, available) {
  if (control.matches(viewerPickers)) {
    control.dataset.available = String(available);
    available &&= !viewerDialogOpen && !viewerDialogsOff;
  }
  control.disabled = !available;
}

function setViewerDialogOpen(open) {
  viewerDialogOpen = open;
  for (const control of document.querySelectorAll(viewerPickers)) {
    if (open) control.dataset.available = String(!control.disabled);
    control.disabled = open || viewerDialogsOff || control.dataset.available === "false";
  }
}

let keptFocus;

function keepFocus() {
  // Disabling a control drops its focus. Give it back unless the user has moved on,
  // also to a control that is disabled in turn: then only that one gets the focus back.
  const focused = document.activeElement;
  if (focused && focused !== document.body) keptFocus = focused;
  return () => {
    if (focused === keptFocus && focused?.isConnected && (!document.activeElement || document.activeElement === document.body)) {
      focused.focus({preventScroll: true});
    }
  };
}

function setViewerNotice(element, text, severity = "info") {
  element.textContent = text;
  element.title = text;
  for (const animation of element.getAnimations()) animation.cancel();
  const emphasise = text && (severity === "warning" || severity === "error");
  if (emphasise) element.dataset.severity = severity;
  else delete element.dataset.severity;
  viewerNotices.update();
  if (!emphasise || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const soft = {color: "#ff555e", backgroundColor: "rgba(255, 62, 75, .12)"};
  const bright = {color: "#ff555e", backgroundColor: "rgba(255, 62, 75, .24)"};
  element.animate([bright, soft, bright, soft],
    {duration: 2000, easing: "ease-in-out"});
}

function setViewerLoading(loading) {
  const canvasStatus = document.getElementById("canvas-status");
  const notice = document.getElementById("loading-status");
  if (loading) {
    canvasStatus.textContent = "Loading…";
    canvasStatus.classList.add("is-loading");
    canvasStatus.hidden = false;
    if (!notice.textContent) setViewerNotice(notice, "Loading…");
  } else if (canvasStatus.classList.contains("is-loading")) {
    canvasStatus.hidden = true;
    canvasStatus.classList.remove("is-loading");
    setViewerNotice(notice, "");
  }
}

if (document.getElementById("canvas-status").classList.contains("is-loading")) setViewerLoading(true);

function scheduleLayerRedraw(viewer) {
  let frame, timer, pointer, lastPaint = -Infinity;
  let dirty = false, readout = false, stale = false;

  function stopWaiting() {
    if (frame !== undefined) cancelAnimationFrame(frame);
    clearTimeout(timer);
    frame = timer = undefined;
  }

  function nextFrame() {
    frame = requestAnimationFrame(() => {
      frame = undefined;
      dirty = false;
      const refreshReadout = readout;
      readout = false;
      viewer.updateGLVolume();
      if (refreshReadout) viewer.createOnLocationChange();
      lastPaint = performance.now();
    });
  }

  function release(event) {
    if (pointer !== event.pointerId) return;
    pointer = undefined;
    if (dirty) {
      stopWaiting();
      nextFrame();
    }
  }

  function cancel() {
    stopWaiting();
    pointer = undefined;
    dirty = readout = false;
  }

  document.addEventListener("viewer-study-stale", () => {
    stale = true;
    cancel();
  });
  window.addEventListener("pointerup", release, true);
  window.addEventListener("pointercancel", release, true);

  return {
    beginDrag(event) {
      if (!stale && event.button === 0) pointer = event.pointerId;
    },
    schedule(refreshReadout = false) {
      if (stale) return;
      dirty = true;
      readout ||= refreshReadout;
      if (frame !== undefined || timer !== undefined) return;
      // Leave time for new pointer input after each costly texture recomposite.
      // Pointer release always paints the latest value on the next frame.
      const wait = pointer === undefined ? 0 : 35 - (performance.now() - lastPaint);
      if (wait > 0) {
        timer = setTimeout(() => { timer = undefined; nextFrame(); }, wait);
      } else nextFrame();
    },
    cancel,
  };
}

function createWorkspaceReadout(isVisible = () => true) {
  // Under the image: the background's name and value, then a line for each layer over it. The crosshair's
  // place stands above the boxes that move it.
  const readout = document.getElementById("readout"), position = document.getElementById("position");
  // A message about the RAS boxes takes the position's line (results.css). It has said its piece once the
  // crosshair is somewhere else.
  const refusal = document.getElementById("world-status");
  const name = document.getElementById("image-name");
  const intensity = document.getElementById("background-voxel-value");
  let displayed = new Map();
  let background, rows = [], beside = "", located = false;
  function clear() {
    displayed.clear();
    background = undefined;
    rows = [];
    located = false;
    readout.textContent = position.textContent = "";
    name.textContent = intensity.textContent = "";
    name.title = "";
  }
  function write() {
    readout.textContent = [...rows, ...(located && beside ? [beside] : [])].join("\n");
  }
  return {
    clear,
    // One more line, for the image that is shown beside the others.
    setBeside(text) {
      beside = text;
      write();
    },
    setLayers(layers) {
      displayed = new Map(layers.map(layer => [layer.volume.id, layer]));
      background = layers.find(layer => layer.kind === "image");
      name.textContent = name.title = background ? background.filename || background.name : "";
      intensity.textContent = "";
      if (!layers.length) clear();
    },
    show(location) {
      if (!displayed.size) return;
      const mm = Array.from(location.mm).slice(0, 3).map(value => Number(value.toFixed(3)));
      const place = "Position (RAS mm)  " + mm.join(", ");
      if (position.textContent && position.textContent !== place) refusal.textContent = "";
      position.textContent = place;
      rows = [];
      located = true;
      let value;
      for (const sample of location.values) {
        const layer = displayed.get(sample.id);
        // Niivue reports the nearest voxel before getValue clamps it to the image bounds.
        if (!layer || !voxelInLayer(layer.volume, sample.vox)) continue;
        if (layer === background) value = formatValue(sample.value, layer.volume);
        else if (isVisible(layer, sample.id)) {
          const quantity = layer.kind === "mask" || layer.kind === "labels" ? "Label" : "Voxel value";
          rows.push(layer.name + "  |  " + quantity + ": " + formatValue(sample.value, layer.volume));
        }
      }
      write();
      intensity.textContent = value === undefined ? "" : "  |  Voxel intensity: " + value;
    },
  };
}

function bindWorkspaceControls(viewer, {initialZoom = 1, onZoom, beside} = {}) {
  const get = id => document.getElementById(id);
  const multi = get("results-multi"), render3d = get("results-3d"), zoom = get("results-zoom");
  const clearLocalZoom = bindWorkspacePanes(viewer, get("results-crosshairs"), {beside});
  createCutControls(viewer);
  const sheet = createSheetControls(viewer), sheetMode = get("results-sheet");
  let center = [0, 0, 0];
  // Whether the slice on its own was opened from the slice sheet, which it then goes back to.
  let fromSheet = false;

  function show(mode, type = null) {
    // `mode` is the button of a view mode, and `type` the slice on its own, if there is one.
    for (const button of [multi, render3d, sheetMode]) button.setAttribute("aria-pressed", String(button === mode));
    fromSheet = mode === sheetMode && type !== null;
    sheet.open(mode === sheetMode && type === null);
    viewer.large = type;
    viewer.setSliceType(mode === render3d ? viewer.sliceTypeRender : viewer.sliceTypeMultiplanar);
  }

  viewer.enlarge = (type, place = null, of = viewer) => {
    // One view on its own, or all of them for null. The 3D view on its own is the 3D mode. `place` is a slice of the
    // sheet, in RAS mm, that is the one to open, and `of` the viewer that it was chosen in: this one or the one
    // beside it.
    if (type === viewer.sliceTypeRender) return show(render3d);
    const mode = viewer.sheet || fromSheet ? sheetMode : multi;
    show(mode, type);
    if (!place) return;
    const axis = type === viewer.sliceTypeAxial ? 2 : type === viewer.sliceTypeCoronal ? 1 : 0;
    const share = of.mm2frac(place, 0, true)[axis];
    // The scan beside this one may not have the slice.
    if (!(share >= 0 && share < 1)) return;
    const position = Array.from(of.scene.crosshairPos).slice(0, 3);
    position[axis] = share;
    of.scene.crosshairPos = position;
    of.drawScene();
    of.createOnLocationChange();
  };

  function applyZoom() {
    clearLocalZoom();
    const scale = zoom.valueAsNumber;
    get("results-zoom-value").value = scale.toFixed(2) + "×";
    const camera = viewer.scene.pan2Dxyzmm;
    const shift = camera[3] - scale;
    viewer.scene.pan2Dxyzmm = [...center.map((value, axis) => camera[axis] + shift * value), scale];
    viewer.setScale(scale);
    onZoom?.(scale);
  }

  // Which side of the axial and coronal slices the patient's left is on, for as long as the tab is open.
  const radiological = get("results-radiological"), sideKey = "rvz-radiological";
  radiological.checked = viewer.opts.isRadiologicalConvention = sessionStorage.getItem(sideKey) === "true";
  radiological.addEventListener("change", () => {
    viewer.opts.isRadiologicalConvention = radiological.checked;
    sessionStorage.setItem(sideKey, String(radiological.checked));
    viewer.drawScene();
  });

  multi.addEventListener("click", () => show(multi));
  render3d.addEventListener("click", () => show(render3d));
  sheetMode.addEventListener("click", () => show(sheetMode));
  get("results-zoom-reset").addEventListener("click", () => {
    zoom.value = "1";
    // Dragging with the middle button moves the slices, and nothing else brings them back.
    viewer.scene.pan2Dxyzmm = [0, 0, 0, 1];
    applyZoom();
  });
  zoom.addEventListener("input", applyZoom);
  get("results-zoom-out").addEventListener("click", () => { zoom.stepDown(2); applyZoom(); });
  get("results-zoom-in").addEventListener("click", () => { zoom.stepUp(2); applyZoom(); });
  show(multi);
  if (initialZoom !== 1) {
    zoom.value = initialZoom;
    applyZoom();
  }
  return volume => {
    clearLocalZoom();
    center = Array.from(volume.convertFrac2MM([0.5, 0.5, 0.5], true)).slice(0, 3);
    const scale = zoom.valueAsNumber;
    viewer.scene.pan2Dxyzmm = [...center.map(value => (1 - scale) * value), scale];
  };
}
