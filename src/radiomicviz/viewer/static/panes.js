"use strict";

function paneBounds(tile) {
  const [x, y, w, h] = tile.leftTopWidthHeight;
  return [Math.min(x, x + w), y, Math.abs(w), h];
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
  let projections = new Map();

  function arrangeBeside(other, width, height, gap, fields) {
    // Next to another viewer the canvas is narrow and tall: the axial slice gets most of it, the other two
    // slices share the row below, and there is no 3D pane. Each pane has the same scale in both viewers, so
    // that a structure is as large in one as in the other.
    const theirs = slices.map(type => other.screenFieldOfViewExtendedMM(type).fovMM);
    const [coronalRoom, sagittalRoom, axialRoom] = fields.map(([w, h], index) =>
      [Math.max(w, theirs[index][0]), Math.max(h, theirs[index][1])]);
    const top = 30 * canvas.width / Math.max(1, canvas.clientWidth);
    const tall = height - top - gap * 2, wide = width - gap * 2, half = (wide - gap) / 2;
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
    const other = beside();
    if (other?.volumes.length) return arrangeBeside(other, width, height, gap, fields);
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
    const camera = viewer.scene.pan2Dxyzmm;
    if (localZoom.has(type)) viewer.scene.pan2Dxyzmm = localZoom.get(type);
    try {
      return draw2D(rect, type, slice, imageSizes.get(type));
    } finally {
      viewer.scene.pan2Dxyzmm = camera;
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
        if (lines) {
          const [left, top, w, h] = tile.leftTopWidthHeight;
          const [u, v] = viewer.swizzleVec3MM(world, tile.axCorSag);
          const x = Math.round(left + (u - tile.leftTopMM[0]) / tile.fovMM[0] * w - lineW / 2);
          const y = Math.round(top + (1 - (v - tile.leftTopMM[1]) / tile.fovMM[1]) * h - lineH / 2);
          context.fillStyle = "#bf0000";
          context.fillRect(x, bounds[1], lineW, bounds[3]);
          context.fillRect(bounds[0], y, bounds[2], lineH);
        }
        if (letters) drawDirections(tile, bounds, dpr);
      }
      context.restore();
    }
  }

  const drawScene = viewer.drawScene.bind(viewer);
  viewer.drawScene = (...args) => {
    projections = new Map();
    arrangePanes();
    const result = drawScene(...args);
    drawAnnotations();
    return result;
  };
  enabled.addEventListener("change", () => {
    viewer.opts.show3Dcrosshair = enabled.checked;
    viewer.drawScene();
  });

  canvas.addEventListener("wheel", event => {
    // Over a slice, the wheel alone moves to the next one, which NiiVue does. With Shift it moves five. With
    // Ctrl it zooms that slice, and so does a pinch on a touchpad, which a browser reports as the wheel with
    // Ctrl. Over the 3D view, all of them are NiiVue's, which zooms it.
    if (!viewer.volumes.length || viewer.opts.sliceType !== viewer.sliceTypeMultiplanar) return;
    const bounds = canvas.getBoundingClientRect();
    const pos = [(event.clientX - bounds.left) * canvas.width / bounds.width,
      (event.clientY - bounds.top) * canvas.height / bounds.height];
    const tile = viewer.screenSlices.find(tile => {
      if (tile.axCorSag > sagittal) return false;
      const [x, y, w, h] = paneBounds(tile);
      return pos[0] >= x && pos[0] < x + w && pos[1] >= y && pos[1] < y + h;
    });
    if (!tile || !(event.shiftKey || event.ctrlKey)) return;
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
