"use strict";

// Keys for the Multi viewer. Most of them press one of the page's own controls, so that a key and its button
// do the same. "?" lists them.

function createShortcuts({viewer, compare}) {
  // `compare` has the viewer beside the first one, if there is one.
  const get = id => document.getElementById(id);
  const list = get("shortcut-list"), opener = get("shortcut-button");
  // Where the pointer is on the page, and the slice that a key last acted on.
  let pointer = null, pane = null;
  let hiding = false;

  document.addEventListener("pointermove", event => { pointer = [event.clientX, event.clientY]; }, {passive: true});
  document.addEventListener("pointerdown", event => { pointer = [event.clientX, event.clientY]; }, {passive: true});
  document.documentElement.addEventListener("pointerleave", () => { pointer = null; });

  const views = () => [viewer, compare.viewer].filter(of => of?.volumes.length);

  function activePane() {
    // The slice under the pointer, in either viewer. Otherwise the one that a key used last, or the axial one if
    // it is on display.
    for (const of of pointer ? views() : []) {
      const {tile} = paneAt(of, ...pointer) || {};
      if (tile && tile.axCorSag <= of.sliceTypeSagittal) return (pane = {of, type: tile.axCorSag});
    }
    const shown = ({of, type}) => views().includes(of) && of.screenSlices.some(tile => tile.axCorSag === type);
    if (!pane || !shown(pane)) {
      const {sliceTypeAxial, sliceTypeCoronal, sliceTypeSagittal} = viewer;
      pane = [sliceTypeAxial, sliceTypeCoronal, sliceTypeSagittal].map(type => ({of: viewer, type})).find(shown) || null;
    }
    return pane;
  }

  function enlarge() {
    // The pane under the pointer on its own, or all of them again.
    if (!viewer.volumes.length) return false;
    // A slice can be narrower than its pane, which is under the pointer all the same.
    const slot = (pointer ? views() : []).flatMap(of => {
      const {left, top, width, height} = of.canvas.getBoundingClientRect();
      const x = (pointer[0] - left) / width, y = (pointer[1] - top) / height;
      return (of.customLayout || []).filter(({position: [l, t, w, h]}) => x >= l && x < l + w && y >= t && y < t + h);
    })[0];
    viewer.enlarge(viewer.isAlone() ? null : slot?.sliceType ?? activePane()?.type ?? null);
    return true;
  }

  function move(along, direction) {
    // One voxel of the first layer: to the next slice of a pane, or across it.
    const target = activePane();
    if (!target) return false;
    const {of, type} = target;
    const sizes = of.volumes[0].dimsRAS.slice(1, 4);
    const position = Array.from(of.scene.crosshairPos).slice(0, 3);
    let axis = type === of.sliceTypeAxial ? 2 : type === of.sliceTypeCoronal ? 1 : 0;
    if (along === "across") {
      // Whichever axis of the slice runs across the screen, and whichever way: a pane can show the left side
      // of the head on its right. The pane's own measures say so, also for a place that it does not show.
      const tile = of.screenSlices.find(tile => tile.axCorSag === type);
      if (!tile) return false;
      const world = at => Array.from(of.frac2mm(at, 0, true)).slice(0, 3);
      const here = world(position);
      let widest = 0;
      for (const candidate of [0, 1, 2].filter(index => index !== axis)) {
        const beside = position.slice();
        beside[candidate] += 1 / sizes[candidate];
        const step = world(beside).map((value, index) => value - here[index]);
        const shift = of.swizzleVec3MM(step, type)[0] * tile.leftTopWidthHeight[2] / tile.fovMM[0];
        if (Math.abs(shift) > Math.abs(widest)) {
          widest = shift;
          axis = candidate;
        }
      }
      if (!widest) return false;
      direction *= Math.sign(widest);
    }
    stepCrosshair(of, axis, direction);
    return true;
  }

  // A control that the page has put away has nothing to do. One in the folded sidebar is only out of sight.
  const usable = control => control && !control.disabled && !control.closest("[hidden]:not(#results-sidebar)");

  function press(id) {
    const control = get(id);
    if (!usable(control)) return false;
    control.click();
    return true;
  }

  function frame(direction) {
    const slider = get("frame-index");
    if (!usable(slider)) return false;
    const before = slider.value;
    if (direction > 0) slider.stepUp();
    else slider.stepDown();
    if (slider.value !== before) slider.dispatchEvent(new Event("input", {bubbles: true}));
    return true;
  }

  function hide(hidden) {
    // Hides every layer over the first one while a key is held. Nothing about the layers changes.
    if (hiding === hidden) return;
    hiding = viewer.overlaysHidden = hidden;
    if (viewer.volumes.length) viewer.drawScene();
  }

  // The slices take their overlays' opacity from a setting of the viewer, and the 3D view takes the number
  // of overlays from one of its shader. Both are as they were once the picture is drawn.
  const draw = viewer.drawScene;
  viewer.drawScene = (...args) => {
    if (!viewer.overlaysHidden) return draw(...args);
    const {gl, renderShader} = viewer;
    const count = shown => {
      renderShader.use(gl);
      gl.uniform1f(renderShader.uniforms.overlays, shown);
    };
    viewer.overlayAlphaShader = 0;
    count(0);
    try {
      return draw(...args);
    } finally {
      viewer.overlayAlphaShader = 1;
      count(viewer.overlays.length);
    }
  };

  const keys = {
    ArrowUp: () => move("through", 1),
    ArrowDown: () => move("through", -1),
    ArrowRight: () => move("across", 1),
    ArrowLeft: () => move("across", -1),
    ",": () => frame(-1),
    ".": () => frame(1),
    p: () => press("frame-play"),
    "1": () => press("results-multi"),
    "2": () => press("results-3d"),
    f: enlarge,
    Escape: () => {
      // Closes an open popup first, which the browser does.
      if (document.querySelector(":popover-open") || !viewer.isAlone()) return false;
      return enlarge();
    },
    c: () => press("results-crosshairs"),
    "+": () => press("results-zoom-in"),
    "=": () => press("results-zoom-in"),
    "-": () => press("results-zoom-out"),
    r: () => press("results-zoom-reset"),
    "?": () => {
      list.togglePopover();
      return true;
    },
  };

  function typing(target) {
    // A field, a list or a slider has its own use for keys, and so has a popup that is open.
    if (!(target instanceof Element)) return false;
    // The open File menu too. An open "Spatial geometry information" has no use for keys.
    if (target.closest("input, select, textarea, [contenteditable], [role=separator], #viewer-file[open]")) return true;
    // A list that the page has switched off for a moment gets the keyboard back (keepFocus in workspace.js).
    // Its keys are not for the image meanwhile.
    const active = document.activeElement;
    if (keptFocus?.disabled && keptFocus.isConnected && (!active || active === document.body)) return true;
    const open = document.querySelector(":popover-open");
    return Boolean(open && open !== list);
  }

  document.addEventListener("keydown", event => {
    if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
    const key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
    // The frame slider has no use for the keys that are about frames too, such as P to play on from there.
    if (typing(event.target) && !([",", ".", "p"].includes(key) && event.target.id === "frame-index")) return;
    if (key === "h") {
      // The browser repeats a key that is held.
      event.preventDefault();
      return hide(true);
    }
    // A key that is held down goes on stepping and zooming, but switches nothing back and forth.
    if (event.repeat && ["1", "2", "f", "p", "c", "r", "?"].includes(key)) return event.preventDefault();
    if (keys[key]?.()) event.preventDefault();
  });
  document.addEventListener("keyup", event => {
    if (event.key.toLowerCase() === "h") hide(false);
  });
  // A key that is released while another window has the keyboard never says so here.
  window.addEventListener("blur", () => hide(false));

  list.addEventListener("beforetoggle", event => {
    if (event.newState !== "open") return;
    // Under its button, or in the window's corner where a narrow window has no room for the button.
    const anchor = opener.getBoundingClientRect();
    const shown = anchor.width > 0;
    list.style.top = (shown ? anchor.bottom + 4 : 8) + "px";
    list.style.right = (shown ? Math.max(4, window.innerWidth - anchor.right) : 4) + "px";
  });
  list.addEventListener("toggle", event => opener.setAttribute("aria-expanded", String(event.newState === "open")));
}
