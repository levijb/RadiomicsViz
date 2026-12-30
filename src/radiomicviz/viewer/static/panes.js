"use strict";

function paneBounds(tile) {
  const [x, y, w, h] = tile.leftTopWidthHeight;
  return [Math.min(x, x + w), y, Math.abs(w), h];
}

function paneAt(viewer, clientX, clientY) {
  // The pane that lies at a place of the window, and that place in the canvas's own pixels.
  const canvas = viewer.canvas, bounds = canvas.getBoundingClientRect();
  if (!viewer.volumes.length || !bounds.width || !bounds.height) return null;
  const pos = [(clientX - bounds.left) * canvas.width / bounds.width,
    (clientY - bounds.top) * canvas.height / bounds.height];
  const tile = viewer.screenSlices.find(tile => {
    const [x, y, w, h] = paneBounds(tile);
    return pos[0] >= x && pos[0] < x + w && pos[1] >= y && pos[1] < y + h;
  });
  return tile ? {tile, pos} : null;
}

function slotAt(viewer, clientX, clientY) {
  // The slot of the layout at a place of the window. A slice can be narrower than its slot.
  const {left, top, width, height} = viewer.canvas.getBoundingClientRect();
  const x = (clientX - left) / width, y = (clientY - top) / height;
  return (viewer.customLayout || []).find(({position: [l, t, w, h]}) => x >= l && x < l + w && y >= t && y < t + h);
}

function createPaneButtons(viewer) {
  // A button in the corner of each pane, which makes that pane fill the viewer. Alone, the pane keeps its button,
  // which then brings all of them back.
  const host = viewer.canvas.parentElement;
  const names = new Map([[viewer.sliceTypeCoronal, "coronal slice"], [viewer.sliceTypeSagittal, "sagittal slice"],
    [viewer.sliceTypeAxial, "axial slice"], [viewer.sliceTypeRender, "3D view"]]);
  const icons = {
    grow: "M8.5 1.5h4v4M12.5 1.5 8 6M5.5 12.5h-4v-4M1.5 12.5 6 8",
    back: "M1.5 1.5h4.4v4.4H1.5zM8.1 1.5h4.4v4.4H8.1zM1.5 8.1h4.4v4.4H1.5zM8.1 8.1h4.4v4.4H8.1z",
  };
  const buttons = new Map(Array.from(names, ([type]) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "pane-button";
    button.hidden = true;
    button.innerHTML = '<svg viewBox="0 0 14 14" aria-hidden="true"><path/></svg>';
    button.addEventListener("click", () => viewer.enlarge(viewer.isAlone() ? null : type));
    // The wheel over the button is meant for the pane under it.
    button.addEventListener("wheel", event => {
      event.preventDefault();
      viewer.canvas.dispatchEvent(new WheelEvent("wheel", event));
    }, {passive: false});
    // As over the image, the right mouse button opens no menu.
    button.addEventListener("contextmenu", event => event.preventDefault());
    host.append(button);
    return [type, button];
  }));
  // A press moves the panes, so the second click of a double-click would land on something else.
  let pressed = false;
  for (const type of ["mousedown", "mouseup", "click", "dblclick"]) {
    host.addEventListener(type, event => {
      if (event.detail > 1 && pressed) {
        event.preventDefault();
        event.stopImmediatePropagation();
      } else if (type === "click") pressed = Boolean(event.target.closest(".pane-button"));
    }, true);
  }
  // A drag that crosses a button, or ends on one, is the image's from start to end.
  const drag = held => host.classList.toggle("is-dragged", held);
  viewer.canvas.addEventListener("pointerdown", () => drag(true));
  window.addEventListener("pointerup", () => drag(false), true);
  window.addEventListener("pointercancel", () => drag(false), true);
  let placed = "";
  return panes => {
    // `panes` has the type of each pane on display and its place in shares of the canvas.
    const alone = viewer.isAlone(), next = JSON.stringify([alone, panes]);
    if (next === placed) return;
    placed = next;
    for (const [type, button] of buttons) {
      const pane = panes.find(pane => pane.sliceType === type);
      const focused = document.activeElement === button;
      button.hidden = !pane;
      if (!pane) {
        if (focused) viewer.canvas.focus({preventScroll: true});
        continue;
      }
      const [x, y, w] = pane.position;
      button.style.left = "calc(" + (x + w) * 100 + "% - 28px)";
      button.style.top = "calc(" + y * 100 + "% + 4px)";
      button.querySelector("path").setAttribute("d", alone ? icons.back : icons.grow);
      const label = alone ? "Show all views" : "Enlarge the " + names.get(type);
      button.title = label + " (F)";
      button.setAttribute("aria-label", label);
    }
  };
}

function stepCrosshair(viewer, axis, count) {
  // Move the crosshair `count` voxels of the first layer along an axis of the image (0, 1 or 2: towards right,
  // anterior or superior). It ends in the middle of a voxel, and no further than the last one.
  const size = viewer.volumes[0].dimsRAS[axis + 1];
  const position = Array.from(viewer.scene.crosshairPos).slice(0, 3);
  // From the voxel that holds the crosshair, as NiiVue counts it. The crosshair of an image with an even number
  // of voxels starts between two.
  const voxel = Math.min(size - 1, Math.max(0, Math.round(position[axis] * size - 0.5) + count));
  const next = (voxel + 0.5) / size;
  if (next === position[axis]) return;
  position[axis] = next;
  viewer.scene.crosshairPos = position;
  viewer.drawScene();
  viewer.createOnLocationChange();
}

function bindWorkspacePanes(viewer, enabled, {overlay: overlayId = "slice-crosshairs", beside = () => null} = {}) {
  // `beside` gives the viewer that is shown next to this one, if there is one.
  const overlay = document.getElementById(overlayId);
  const context = overlay.getContext("2d");
  const canvas = viewer.canvas;
  const axial = viewer.sliceTypeAxial, coronal = viewer.sliceTypeCoronal;
  const sagittal = viewer.sliceTypeSagittal, render = viewer.sliceTypeRender;
  const slices = [coronal, sagittal, axial];
  const localZoom = new Map();
  // The cameras of the panes that were zoomed on their own, for a viewer beside this one to follow.
  viewer.paneCameras = localZoom;
  let imageSizes = new Map();
  // Where each slice of the sheet lies, as a share of this viewer's image.
  let shares = [];
  let projections = new Map();
  // The slice that fills the viewer on its own, if one does. The 3D view on its own is the page's 3D mode.
  viewer.large ??= null;
  viewer.isAlone = () => viewer.large !== null || viewer.opts.sliceType === render;
  const placeButtons = createPaneButtons(viewer);

  const axisOf = type => (type === axial ? 2 : type === coronal ? 1 : 0);

  function arrangeSheet(width, height, gap, top, field, room) {
    // The slices of the sheet in rows, as large as they fit, at a scale that shows `room` mm each way.
    const {type, places} = viewer.sheet;
    // The button that folds the sidebar lies over the left edge.
    const left = gap * 4.5;
    let best;
    for (let columns = 1; columns <= places.length; columns++) {
      const rows = Math.ceil(places.length / columns);
      const w = (width - left - gap * columns) / columns, h = (height - top - gap * rows) / rows;
      const scale = Math.min(w / room[0], h / room[1]);
      if (!best || scale > best.scale) best = {columns, w, h, scale};
    }
    if (!(best.scale > 0)) return;
    shares = places.map(place => viewer.mm2frac(place, 0, true)[axisOf(type)]);
    imageSizes.set(type, field.map(size => size * best.scale));
    // NiiVue hands `sliceMM` to draw2D(), which takes it for the slice's number.
    viewer.customLayout = places.map((place, index) => ({sliceType: type, sliceMM: index, place, position: [
      (left + (index % best.columns) * (best.w + gap)) / width,
      (top + Math.floor(index / best.columns) * (best.h + gap)) / height, best.w / width, best.h / height]}));
  }

  function arrangeBeside(other, width, height, gap, fields, fill) {
    // Next to another viewer the canvas is narrow and tall: the axial slice gets most of it, the other two
    // slices share the row below, and there is no 3D pane. Each pane has the same scale in both viewers, so
    // that a structure is as large in one as in the other.
    const theirs = slices.map(type => other.screenFieldOfViewExtendedMM(type).fovMM);
    const [coronalRoom, sagittalRoom, axialRoom] = fields.map(([w, h], index) =>
      [Math.max(w, theirs[index][0]), Math.max(h, theirs[index][1])]);
    const top = 30 * canvas.width / Math.max(1, canvas.clientWidth);
    if (viewer.sheet) {
      const {type} = viewer.sheet;
      return arrangeSheet(width, height, gap / 2, top, fields[slices.indexOf(type)],
        [axialRoom, coronalRoom, sagittalRoom][type]);
    }
    const tall = height - top - gap * 2, wide = width - gap * 2, half = (wide - gap) / 2;
    if (viewer.large !== null) {
      const room = [axialRoom, coronalRoom, sagittalRoom][viewer.large];
      return fill(top, tall + gap, room);
    }
    const upper = tall * 0.64, lower = tall - upper - gap;
    const axialScale = Math.min(wide / axialRoom[0], upper / axialRoom[1]);
    const lowerScale = Math.min(half / Math.max(coronalRoom[0], sagittalRoom[0]),
      lower / Math.max(coronalRoom[1], sagittalRoom[1]));
    if (!(axialScale > 0 && lowerScale > 0)) return;
    const below = top + upper + gap;
    viewer.customLayout = [[gap, below, half, lower, lowerScale], [gap * 2 + half, below, half, lower, lowerScale],
      [gap, top, wide, upper, axialScale]].map(([x, y, w, h, scale], index) => {
      imageSizes.set(slices[index], fields[index].map(size => size * scale));
      return {sliceType: slices[index], position: [x / width, y / height, w / width, h / height]};
    });
  }

  function arrangePanes() {
    viewer.customLayout = null;
    imageSizes = new Map();
    if (viewer.opts.sliceType !== viewer.sliceTypeMultiplanar || !viewer.volumes.length) return;
    const [,, width, height] = viewer.getBoundsRegion();
    if (!width || !height) return;
    const gap = 8 * canvas.width / Math.max(1, canvas.clientWidth);
    const fields = slices.map(type => viewer.screenFieldOfViewExtendedMM(type).fovMM);
    const fill = (top, tall, room) => {
      // One slice on its own, at a scale that shows `room` mm each way. The button that folds the sidebar lies
      // over the left edge at half height, where the slice has a direction letter.
      const left = gap * 2.5, wide = width - left - gap, type = viewer.large;
      const scale = Math.min(wide / room[0], tall / room[1]);
      if (!(scale > 0)) return;
      imageSizes.set(type, fields[slices.indexOf(type)].map(size => size * scale));
      viewer.customLayout = [{sliceType: type, position: [left / width, top / height, wide / width, tall / height]}];
    };
    const other = beside();
    if (other?.volumes.length) return arrangeBeside(other, width, height, gap, fields, fill);
    if (viewer.sheet) {
      const field = fields[slices.indexOf(viewer.sheet.type)];
      return arrangeSheet(width, height, gap / 2, gap / 2, field, field);
    }
    if (viewer.large !== null) {
      return fill(gap, height - gap * 2, fields[slices.indexOf(viewer.large)]);
    }
    const widest = Math.max(...fields.map(([w]) => w));
    const tallest = Math.max(...fields.map(([, h]) => h));
    let best;
    const quad = [...slices, render];
    for (const columns of [2, 1]) {
      const rows = quad.length / columns;
      const w = (width - gap * (columns + 1)) / columns;
      const h = (height - gap * (rows + 1)) / rows;
      const scale = Math.min(w / widest, h / tallest);
      if (!best || scale > best.scale) best = {columns, w, h, scale};
    }
    const rowWidth = width - gap * (slices.length + 1);
    const rowHeight = height - gap * 2;
    // Give the widest anatomy a little more room while keeping the slots balanced.
    const totalFieldWidth = fields.reduce((sum, [w]) => sum + w, 0);
    const slotWidths = fields.map(([w]) => rowWidth * (0.5 / slices.length + 0.5 * w / totalFieldWidth));
    const rowScale = Math.min(rowHeight / tallest, ...slotWidths.map((w, index) => w / fields[index][0]));
    const useRow = rowScale > Math.max(0, best.scale) * 1.15;
    const scale = useRow ? rowScale : best.scale;
    if (!(scale > 0)) return;
    let rowX = gap;
    viewer.customLayout = (useRow ? slices : quad).map((sliceType, index) => {
      const w = useRow ? slotWidths[index] : best.w;
      const h = useRow ? rowHeight : best.h;
      const x = useRow ? rowX : gap + (index % best.columns) * (w + gap);
      const y = useRow ? gap : gap + Math.floor(index / best.columns) * (h + gap);
      rowX += w + gap;
      if (index < fields.length) imageSizes.set(sliceType, fields[index].map(size => size * scale));
      return {sliceType, position: [x / width, y / height, w / width, h / height]};
    });
  }

  drawWithCut(viewer);
  const drawSlice = viewer.draw2D.bind(viewer);
  const draw2D = (...args) => {
    // An outlined mask is not filled in the slices: they get the overlays without it (outlines.js).
    const slices = viewer.outlines?.slices;
    if (!slices) return drawSlice(...args);
    const gl = viewer.gl, whole = viewer.overlayTexture;
    const show = overlays => {
      viewer.overlayTexture = overlays;
      gl.activeTexture(gl.TEXTURE2);
      gl.bindTexture(gl.TEXTURE_3D, overlays);
    };
    show(slices);
    try {
      return drawSlice(...args);
    } finally {
      show(whole);
    }
  };
  viewer.draw2D = (rect, type, slice, size) => {
    if (!imageSizes.has(type)) return draw2D(rect, type, slice, size);
    // Niivue uses the same pan and scale for the raster and the screen-to-world tile.
    // Apply the per-pane camera only while constructing this tile.
    const {pan2Dxyzmm: camera, crosshairPos: crosshair} = viewer.scene;
    if (viewer.sheet) {
      // A scan beside this one can end before the slice. NiiVue would show its last one there.
      const share = shares[slice];
      if (!(share >= 0 && share < 1)) return;
      // NiiVue shows the slice that the crosshair is in, with the camera, which it ignores for a slice given in mm.
      viewer.scene.crosshairPos = Array.from(crosshair);
      viewer.scene.crosshairPos[axisOf(type)] = share;
    }
    if (localZoom.has(type)) viewer.scene.pan2Dxyzmm = localZoom.get(type);
    try {
      draw2D(rect, type, NaN, imageSizes.get(type));
      if (viewer.sheet) viewer.screenSlices.at(-1).number = slice;
    } finally {
      viewer.scene.pan2Dxyzmm = camera;
      viewer.scene.crosshairPos = crosshair;
    }
  };

  // Collect the render camera from the final native pass without drawing either
  // native crosshair. The annotation canvas composites one guide above the volume.
  viewer.drawCrosshairs3D = (depthTest, opacity, matrix, inSlice) => {
    if (!inSlice && !depthTest && matrix) projections.set(viewer.screenSlices.at(-1), matrix);
  };
  viewer.opts.crosshairColor = [191 / 255, 0, 0, 1];
  viewer.opts.show3Dcrosshair = enabled.checked;
  viewer.opts.isOrientationTextVisible = false;

  function project(world, matrix, rect) {
    const [x, y, z] = world;
    const clip = (row) => matrix[row] * x + matrix[row + 4] * y + matrix[row + 8] * z + matrix[row + 12];
    const w = clip(3);
    if (!Number.isFinite(w) || w <= 0) return null;
    return [rect[0] + (1 + clip(0) / w) * rect[2] / 2, rect[1] + (1 - clip(1) / w) * rect[3] / 2];
  }

  function drawRenderGuide(tile, world, dpr) {
    const matrix = projections.get(tile);
    if (!matrix) return;
    const rect = paneBounds(tile);
    const [min, max] = viewer.sceneExtentsMinMax(true);
    context.strokeStyle = "#bf0000";
    context.lineWidth = dpr;
    context.beginPath();
    for (let axis = 0; axis < 3; axis++) {
      const margin = (max[axis] - min[axis]) * 0.08;
      const a = [...world], b = [...world];
      a[axis] = min[axis] - margin;
      b[axis] = max[axis] + margin;
      const start = project(a, matrix, rect), end = project(b, matrix, rect);
      if (start && end) {
        context.moveTo(...start);
        context.lineTo(...end);
      }
    }
    context.stroke();
  }

  function drawDirections(tile, rect, dpr) {
    const [left, top, w, h] = rect;
    if (w < 24 * dpr || h < 24 * dpr) return;
    const [hLow, hHigh] = tile.axCorSag === sagittal ? ["P", "A"] : ["L", "R"];
    const [vLow, vHigh] = tile.axCorSag === axial ? ["P", "A"] : ["I", "S"];
    const right = tile.leftTopWidthHeight[2] * tile.fovMM[0] > 0;
    const up = tile.fovMM[1] > 0;
    const inset = 9 * dpr;
    context.font = "600 " + 12 * dpr + "px system-ui, sans-serif";
    context.textAlign = "center";
    context.textBaseline = "middle";
    context.lineJoin = "round";
    context.strokeStyle = "#080b14";
    context.lineWidth = 3 * dpr;
    context.fillStyle = "#e0e6f2";
    for (const [text, x, y] of [
      [right ? hLow : hHigh, left + inset, top + h / 2],
      [right ? hHigh : hLow, left + w - inset, top + h / 2],
      [up ? vHigh : vLow, left + w / 2, top + inset],
      [up ? vLow : vHigh, left + w / 2, top + h - inset],
    ]) {
      context.strokeText(text, x, y);
      context.fillText(text, x, y);
    }
  }

  function drawSheetLabels(dpr, frame) {
    // Each slice's place in mm, also of one that this scan does not have, and a frame around the slice that is
    // nearest to the crosshair.
    const {type, places} = viewer.sheet, axis = axisOf(type), size = imageSizes.get(type);
    if (!size) return;
    const chosen = nearestSlice();
    context.save();
    context.font = "600 " + 11 * dpr + "px system-ui, sans-serif";
    context.textAlign = "left";
    context.textBaseline = "alphabetic";
    context.lineJoin = "round";
    viewer.customLayout.forEach(({position: [x, y, w, h]}, index) => {
      const left = x * canvas.width + (w * canvas.width - size[0]) / 2;
      const top = y * canvas.height + (h * canvas.height - size[1]) / 2;
      const text = "RAS"[axis] + " " + Number(places[index][axis].toFixed(1)), marked = frame && index === chosen;
      if (marked) {
        context.strokeStyle = "#ffd34d";
        context.lineWidth = 2 * dpr;
        context.strokeRect(left - dpr, top - dpr, size[0] + 2 * dpr, size[1] + 2 * dpr);
      }
      context.strokeStyle = "#080b14";
      context.lineWidth = 3 * dpr;
      context.fillStyle = marked ? "#ffd34d" : "#c3cde2";
      context.strokeText(text, left + 3 * dpr, top + size[1] - 4 * dpr);
      context.fillText(text, left + 3 * dpr, top + size[1] - 4 * dpr);
    });
    context.restore();
  }

  function nearestSlice() {
    // The number of the sheet's slice that is nearest to the crosshair, of those that this scan has.
    const here = viewer.scene.crosshairPos[axisOf(viewer.sheet.type)];
    return viewer.screenSlices.reduce((best, {number}) =>
      (best === null || Math.abs(shares[number] - here) < Math.abs(shares[best] - here) ? number : best), null);
  }

  function drawAnnotations() {
    if (overlay.width !== canvas.width) overlay.width = canvas.width;
    if (overlay.height !== canvas.height) overlay.height = canvas.height;
    context.clearRect(0, 0, overlay.width, overlay.height);
    // Workaround for a Chromium bug: on Linux (SwiftShader) the accelerated 2D canvas can return to an earlier
    // frame after clear-only frames, so an empty view hides the overlay instead of trusting clearRect.
    overlay.hidden = !viewer.volumes.length;
    if (!viewer.volumes.length || !canvas.clientWidth || !canvas.clientHeight) return;
    const dpr = canvas.width / canvas.clientWidth;
    const lineW = Math.max(1, Math.round(dpr));
    const lineH = Math.max(1, Math.round(canvas.height / canvas.clientHeight));
    const world = viewer.frac2mm(viewer.scene.crosshairPos, 0, true);
    // A saved picture chooses its own marks (picture.js).
    const lines = viewer.annotations ? viewer.annotations.crosshairs : enabled.checked;
    const letters = viewer.annotations ? viewer.annotations.letters : true;
    const chosen = viewer.sheet ? nearestSlice() : null;
    for (const tile of viewer.screenSlices) {
      const bounds = paneBounds(tile);
      context.save();
      context.beginPath();
      context.rect(...bounds);
      context.clip();
      if (tile.axCorSag === render) {
        if (lines) drawRenderGuide(tile, world, dpr);
      } else if (Number.isFinite(tile.sliceFrac)) {
        viewer.outlines?.draw(context, tile, dpr);
        // The sheet has the crosshair in one of its slices, and the letters in the first.
        if (lines && (!viewer.sheet || tile.number === chosen)) {
          const [left, top, w, h] = tile.leftTopWidthHeight;
          const [u, v] = viewer.swizzleVec3MM(world, tile.axCorSag);
          const x = Math.round(left + (u - tile.leftTopMM[0]) / tile.fovMM[0] * w - lineW / 2);
          const y = Math.round(top + (1 - (v - tile.leftTopMM[1]) / tile.fovMM[1]) * h - lineH / 2);
          context.fillStyle = "#bf0000";
          context.fillRect(x, bounds[1], lineW, bounds[3]);
          context.fillRect(bounds[0], y, bounds[2], lineH);
        }
        if (letters && (!viewer.sheet || tile === viewer.screenSlices[0])) drawDirections(tile, bounds, dpr);
      }
      context.restore();
    }
    if (viewer.sheet) drawSheetLabels(dpr, !viewer.annotations || lines);
  }

  const drawScene = viewer.drawScene.bind(viewer);
  viewer.drawScene = (...args) => {
    projections = new Map();
    arrangePanes();
    const result = drawScene(...args);
    drawAnnotations();
    // A saved picture is drawn at another size for a moment, and has no buttons.
    if (!viewer.annotations) placeButtons(viewer.volumes.length && !viewer.sheet ? viewer.customLayout
      || (viewer.opts.sliceType === render ? [{sliceType: render, position: [0, 0, 1, 1]}] : []) : []);
    return result;
  };
  enabled.addEventListener("change", () => {
    viewer.opts.show3Dcrosshair = enabled.checked;
    viewer.drawScene();
  });

  canvas.addEventListener("dblclick", event => {
    // In the sheet, a double-click opens the slice. Elsewhere NiiVue takes it.
    if (!viewer.sheet) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    const slot = slotAt(viewer, event.clientX, event.clientY);
    if (slot) viewer.enlarge(slot.sliceType, slot.place, viewer);
  }, true);

  canvas.addEventListener("wheel", event => {
    // Over a slice, the wheel alone moves to the next one, which NiiVue does. With Shift it moves five. With
    // Ctrl it zooms that slice, and so does a pinch on a touchpad, which a browser reports as the wheel with
    // Ctrl. Over the 3D view, all of them are NiiVue's, which zooms it.
    if (!viewer.volumes.length || viewer.opts.sliceType !== viewer.sliceTypeMultiplanar) return;
    const {tile, pos} = paneAt(viewer, event.clientX, event.clientY) || {};
    if (!tile || tile.axCorSag > sagittal || !(event.shiftKey || event.ctrlKey)) return;
    // A browser may report the wheel with Shift as a sideways one.
    const delta = event.deltaY || event.deltaX;
    if (!delta) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (!event.ctrlKey) {
      // The way the wheel alone goes.
      stepCrosshair(viewer, 2 - tile.axCorSag, delta > 0 ? 5 : -5);
      return;
    }
    const pointed = positionInVolume(viewer.screenXY2TextureFrac(...pos, viewer.screenSlices.indexOf(tile)));
    const anchor = viewer.frac2mm(pointed || viewer.scene.crosshairPos, 0, true);
    const camera = localZoom.get(tile.axCorSag) || viewer.scene.pan2Dxyzmm;
    const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 100 : 1;
    const step = Math.min(250, Math.max(-250, unit * delta));
    // A pinch comes in many small steps, each a hundredth of how far the fingers moved the image's size.
    // A wheel comes in few large ones.
    const pinch = event.deltaMode === 0 && Math.abs(delta) < 40;
    const scale = Math.min(5, Math.max(0.3, camera[3] * Math.exp(-step * (pinch ? 0.01 : 0.0035))));
    const difference = camera[3] - scale;
    localZoom.set(tile.axCorSag, [camera[0] + difference * anchor[0], camera[1] + difference * anchor[1],
      camera[2] + difference * anchor[2], scale]);
    viewer.drawScene();
  }, {capture: true, passive: false});

  function watchResolution() {
    const query = matchMedia("(resolution: " + devicePixelRatio + "dppx)");
    query.addEventListener("change", () => {
      viewer.resizeListener();
      watchResolution();
    }, {once: true});
  }
  watchResolution();
  return () => localZoom.clear();
}
