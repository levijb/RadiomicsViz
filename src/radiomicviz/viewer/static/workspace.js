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

function setViewerNotice(element, text) {
  element.textContent = text;
  element.title = text;
  for (const animation of element.getAnimations()) animation.cancel();
  if (!text) return;
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const soft = {color: "#ff555e", backgroundColor: "rgba(255, 62, 75, .12)"};
  const bright = {color: "#ff555e", backgroundColor: "rgba(255, 62, 75, .24)"};
  element.animate(reduced ? [bright, bright] : [bright, soft, bright, soft],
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

function createWorkspaceReadout(isVisible = () => true) {
  const readout = document.getElementById("readout");
  const name = document.getElementById("background-voxel-name");
  const intensity = document.getElementById("background-voxel-value");
  const heading = document.getElementById("image-name");
  let displayed = new Map();
  let background;
  function clear() {
    readout.textContent = "";
    name.textContent = intensity.textContent = "";
    name.title = "";
  }
  return {
    clear,
    setLayers(layers) {
      displayed = new Map(layers.map(layer => [layer.volume.id, layer]));
      background = layers.find(layer => layer.kind === "image");
      heading.textContent = heading.title = background ? background.filename || background.name : "";
      if (!layers.length) clear();
    },
    show(location) {
      const mm = Array.from(location.mm).slice(0, 3).map(value => Number(value.toFixed(3)));
      const rows = ["World (RAS mm)  " + mm.join(", ")];
      let value;
      for (const sample of location.values) {
        const layer = displayed.get(sample.id);
        // Niivue reports the nearest voxel before getValue clamps it to the image bounds.
        if (!layer || !voxelInLayer(layer.volume, sample.vox)) continue;
        if (layer === background) value = sample.value;
        else if (isVisible(layer, sample.id)) {
          const quantity = layer.kind === "mask" || layer.kind === "labels" ? "Label" : "Voxel value";
          rows.push(layer.name + "  |  " + quantity + ": " + sample.value);
        }
      }
      readout.textContent = rows.join("\n");
      name.textContent = name.title = heading.textContent;
      intensity.textContent = value === undefined ? "" : "  |  Voxel intensity: " + value;
    },
  };
}

function bindSliceCrosshairs(viewer, enabled) {
  const overlay = document.getElementById("slice-crosshairs");
  const context = overlay.getContext("2d");
  const canvas = viewer.canvas;
  const nativeCrosshairs = viewer.drawCrosshairs3D.bind(viewer);
  // The pinned Niivue release uses the same 3D geometry for both slice and render tiles.
  viewer.drawCrosshairs3D = (depthTest, opacity, matrix, inSlice, sliceMM) => {
    if (!inSlice) nativeCrosshairs(depthTest, opacity, matrix, inSlice, sliceMM);
  };

  function drawCrosshairs() {
    if (overlay.width !== canvas.width) overlay.width = canvas.width;
    if (overlay.height !== canvas.height) overlay.height = canvas.height;
    context.clearRect(0, 0, overlay.width, overlay.height);
    if (!enabled.checked || !viewer.volumes.length || !canvas.clientWidth || !canvas.clientHeight) return;
    const width = Math.max(1, Math.round(canvas.width / canvas.clientWidth));
    const height = Math.max(1, Math.round(canvas.height / canvas.clientHeight));
    const world = viewer.frac2mm(viewer.scene.crosshairPos, 0, viewer.opts.isSliceMM);
    context.fillStyle = "#ff0000";
    for (const tile of viewer.screenSlices) {
      if (tile.axCorSag > viewer.sliceTypeSagittal || !Number.isFinite(tile.sliceFrac)) continue;
      const [left, top, w, h] = tile.leftTopWidthHeight;
      const [u, v] = viewer.swizzleVec3MM(world, tile.axCorSag);
      const x = Math.round(left + (u - tile.leftTopMM[0]) / tile.fovMM[0] * w - width / 2);
      const y = Math.round(top + (1 - (v - tile.leftTopMM[1]) / tile.fovMM[1]) * h - height / 2);
      const startX = Math.ceil(Math.min(left, left + w)), endX = Math.floor(Math.max(left, left + w));
      const startY = Math.ceil(top), endY = Math.floor(top + h);
      context.save();
      context.beginPath();
      context.rect(startX, startY, endX - startX, endY - startY);
      context.clip();
      context.fillRect(x, startY, width, endY - startY);
      context.fillRect(startX, y, endX - startX, height);
      context.restore();
    }
  }

  const drawScene = viewer.drawScene.bind(viewer);
  viewer.drawScene = (...args) => {
    const result = drawScene(...args);
    drawCrosshairs();
    return result;
  };
  function watchResolution() {
    const query = matchMedia("(resolution: " + devicePixelRatio + "dppx)");
    query.addEventListener("change", () => {
      viewer.resizeListener();
      watchResolution();
    }, {once: true});
  }
  watchResolution();

  viewer.opts.show3Dcrosshair = enabled.checked;
  enabled.addEventListener("change", () => {
    viewer.opts.show3Dcrosshair = enabled.checked;
    viewer.drawScene();
  });
}

function bindWorkspaceControls(viewer) {
  const get = id => document.getElementById(id);
  const multi = get("results-multi"), render3d = get("results-3d"), zoom = get("results-zoom");

  function setViewMode(is3D) {
    multi.setAttribute("aria-pressed", String(!is3D));
    render3d.setAttribute("aria-pressed", String(is3D));
    viewer.setSliceType(is3D ? viewer.sliceTypeRender : viewer.sliceTypeMultiplanar);
  }

  function applyZoom() {
    const scale = zoom.valueAsNumber;
    get("results-zoom-value").value = scale.toFixed(2) + "×";
    viewer.scene.pan2Dxyzmm[3] = scale;
    viewer.setScale(scale);
  }

  multi.addEventListener("click", () => setViewMode(false));
  render3d.addEventListener("click", () => setViewMode(true));
  bindSliceCrosshairs(viewer, get("results-crosshairs"));
  zoom.addEventListener("input", applyZoom);
  get("results-zoom-out").addEventListener("click", () => { zoom.stepDown(2); applyZoom(); });
  get("results-zoom-in").addEventListener("click", () => { zoom.stepUp(2); applyZoom(); });
  setViewMode(false);
}
