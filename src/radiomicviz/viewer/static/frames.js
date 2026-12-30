"use strict";

function createNiivue(options) {
  // NiiVue would open a dropped file itself, and its hidden keys change the view, the crosshair, the clip plane and
  // what the mouse does, behind the page's own controls and keys.
  const viewer = new niivue.Niivue({...options, dragAndDropEnabled: false});
  viewer.keyDownListener = viewer.keyUpListener = () => {};
  viewer.calculateNewRange = () => setRangeFromBox(viewer);
  return viewer;
}

function setRangeFromBox(viewer) {
  // The range of the voxels that the right mouse button's box touches, in the slice where it was begun. NiiVue's own
  // function counts voxels along the patient's axes but reads them in the order of the file, so it measured elsewhere.
  // It also took the whole block between two corners, which in a tilted scan is not what lies under the box.
  const [volume] = viewer.volumes;
  const {dragStart, dragEnd} = viewer.uiData;
  if (!volume?.img || (dragStart[0] === dragEnd[0] && dragStart[1] === dragEnd[1])) return;
  const [tile, last] = [dragStart, dragEnd].map(([x, y]) => viewer.screenSlices.findIndex(
    (_, index) => viewer.screenXY2TextureFrac(x, y, index)[0] >= 0));
  if (tile < 0 || last < 0) return; // Not on a slice.
  const {img, dimsRAS, img2RASstart: start, img2RASstep: step} = volume;
  const [left, top] = [0, 1].map(axis => Math.min(dragStart[axis], dragEnd[axis]));
  const [width, height] = [0, 1].map(axis => Math.abs(dragStart[axis] - dragEnd[axis]));
  // A slice is flat on screen, also in a tilted scan. So three points of its pane say which voxel is drawn where.
  const {axCorSag, leftTopWidthHeight: [paneX, paneY, paneWidth, paneHeight]} = viewer.screenSlices[tile];
  const voxel = (x, y) => {
    const place = viewer.screenXY2TextureFrac(paneX + x * paneWidth, paneY + y * paneHeight, tile, false);
    return [0, 1, 2].map(axis => place[axis] * dimsRAS[axis + 1]);
  };
  const anchor = voxel(0.25, 0.25);
  const across = voxel(0.75, 0.25).map((value, axis) => (value - anchor[axis]) / (paneWidth / 2));
  const along = voxel(0.25, 0.75).map((value, axis) => (value - anchor[axis]) / (paneHeight / 2));
  const corner = anchor.map((value, axis) => value + (left - paneX - paneWidth / 4) * across[axis]
    + (top - paneY - paneHeight / 4) * along[axis]);
  const depth = 2 - axCorSag;
  const [i, j] = [0, 1, 2].filter(axis => axis !== depth);
  const within = (index, axis) => Math.min(Math.max(index, 0), dimsRAS[axis + 1] - 1);
  const span = axis => [Math.min, Math.max].map(end => within(Math.floor(
    corner[axis] + end(0, width * across[axis]) + end(0, height * along[axis])), axis));
  // Back from voxels to the screen, and how far a voxel reaches from its middle there.
  const area = across[i] * along[j] - across[j] * along[i];
  const halfWidth = (Math.abs(along[i]) + Math.abs(along[j])) / Math.abs(2 * area);
  const halfHeight = (Math.abs(across[i]) + Math.abs(across[j])) / Math.abs(2 * area);
  // A crosshair on the border between two slices belongs to one of them only by its rounding. Take the one it reads.
  const crosshair = viewer.scene.crosshairPos[depth] * dimsRAS[depth + 1];
  const level = Math.floor(Math.abs(corner[depth] - crosshair) < 0.001 ? crosshair : corner[depth]);
  const slice = start[depth] + within(level, depth) * step[depth];
  const [firstI, lastI] = span(i), [firstJ, lastJ] = span(j);
  let low = Infinity, high = -Infinity;
  for (let b = firstJ; b <= lastJ; b++) {
    for (let a = firstI; a <= lastI; a++) {
      const di = a + 0.5 - corner[i], dj = b + 0.5 - corner[j];
      const x = (along[j] * di - along[i] * dj) / area, y = (across[i] * dj - across[j] * di) / area;
      if (x < -halfWidth || x > width + halfWidth || y < -halfHeight || y > height + halfHeight) continue;
      const value = img[slice + start[i] + a * step[i] + start[j] + b * step[j]];
      if (value < low) low = value;
      if (value > high) high = value;
    }
  }
  if (!(low < high)) return;
  volume.cal_min = volume.intensityRaw2Scaled(low);
  volume.cal_max = volume.intensityRaw2Scaled(high);
  viewer.onIntensityChange(volume);
}

// The browser would leave the viewer to open a file dropped elsewhere on the page. Where the viewer takes dropped files,
// drop.js says so after this.
for (const type of ["dragenter", "dragover", "drop"]) {
  window.addEventListener(type, event => {
    if (!event.dataTransfer?.types.includes("Files")) return;
    event.preventDefault();
    event.stopPropagation();
    event.dataTransfer.dropEffect = "none";
  }, true);
}

function resetView(nv) {
  // The mouse also sets the contrast, pans, and turns and zooms the 3D view. This undoes all of it.
  if (!nv?.volumes.length) return;
  const [background] = nv.volumes;
  background.cal_min = background.robust_min;
  background.cal_max = background.robust_max;
  nv.scene.crosshairPos = [0.5, 0.5, 0.5];
  nv.scene.pan2Dxyzmm = [0, 0, 0, 1];
  nv.scene.volScaleMultiplier = 1;
  nv.setRenderAzimuthElevation(110, 10); // NiiVue's starting camera
  nv.updateGLVolume();
  nv.createOnLocationChange();
}

function latestRequest() {
  // Each call supersedes the previous one. A late response must check its ticket before changing the page.
  let latest = 0;
  return () => {
    const ticket = ++latest;
    return () => ticket === latest;
  };
}

function setDisplayRange(volume, low, high) {
  // The right mouse button changes only the cal range. A double-click and Reset view return to the robust one.
  volume.cal_min = volume.robust_min = low;
  volume.cal_max = volume.robust_max = high;
}

function setGradient(volume, name) {
  // Changing the gradient recalculates NiiVue's display window, which does not depend on it.
  const {cal_min, cal_max, robust_min, robust_max} = volume;
  volume.setColormap(name);
  Object.assign(volume, {cal_min, cal_max, robust_min, robust_max});
}

function measureRange(volume, wholeGrid, ignoreZeroVoxels = false) {
  // NiiVue measures only the central half of the grid along each axis, but a cropped map reaches its edges.
  // An infinite value would leave it without a range.
  const measure = () => {
    volume.ignoreZeroVoxels = ignoreZeroVoxels;
    volume.calMinMax(undefined, !wholeGrid);
  };
  if (wholeGrid) measure();
  if (Number.isFinite(volume.global_min) && Number.isFinite(volume.global_max)) return;
  const values = volume.img;
  volume.img = values.map(value => (Number.isFinite(value) ? value : NaN));
  measure();
  volume.img = values;
}

function keepFiniteMapMinimumVisible(volume) {
  // The scalar shader reserves the first palette texel for transparency.
  // Move the display minimum below finite data, leaving NaN and the space
  // outside the map transparent without changing measured voxels.
  const minimum = Math.min(volume.global_min, volume.cal_min);
  const lower = Math.fround(minimum - Math.max(1, Math.abs(minimum)) * 1e-6);
  if (Number.isFinite(lower) && lower < minimum) setDisplayRange(volume, lower, volume.cal_max);
  return minimum;
}

function frameTime(layer, frame) {
  // When a frame was measured, if the file says so.
  const time = layer?.time;
  return time ? Number((time.origin + frame * time.step).toPrecision(8)) + " " + time.unit : "";
}

function createFrameNavigation(nv, onFrame, worldFor3D = false) {
  const sliderControls = document.getElementById("frame-controls");
  const ras = document.getElementById("ras-controls");
  const slider = document.getElementById("frame-index");
  const position = document.getElementById("frame-position");
  const go = document.getElementById("world-go");
  const status = document.getElementById("world-status");
  const coordinates = ["r", "a", "s"].map(axis => document.getElementById("world-" + axis));
  let driver, paused = null;
  // Told when another sequence is chosen ("chosen"), and when a frame is on display ("shown") or cannot be ("failed").
  let watch = () => {};
  const same = (a, b) => a?.id === b?.id && a?.revision === b?.revision;
  slider.addEventListener("input", onFrame);
  function navigate() {
    if (go.disabled || !nv.volumes.length) return;
    if (coordinates.some(input => input.validity.badInput
        || (input.value !== "" && !Number.isFinite(input.valueAsNumber)))) {
      status.textContent = "Enter valid numbers for R, A and S.";
      return;
    }
    if (coordinates.some(input => input.value === "")) {
      status.textContent = "Enter all three coordinates in mm. Use 0 for an axis you haven't changed.";
      return;
    }
    const location = positionInVolume(nv.mm2frac(coordinates.map(input => input.valueAsNumber), 0, true));
    if (!location) {
      status.textContent = "That RAS location is outside the displayed volume.";
      return;
    }
    status.textContent = "";
    nv.scene.crosshairPos = location;
    nv.drawScene();
    nv.createOnLocationChange();
  }
  go.addEventListener("click", navigate);
  for (const input of coordinates) {
    input.addEventListener("input", () => { status.textContent = ""; });
    input.addEventListener("keydown", event => {
      if (event.key === "Enter") {
        event.preventDefault();
        navigate();
      }
    });
  }
  function ready(enabled) {
    go.disabled = !enabled;
    for (const input of coordinates) input.disabled = !enabled;
  }
  return {
    // While a sequence plays, its frames follow each other without a word about loading.
    playing: false,
    watch(listener) { watch = listener; },
    choose(layer, inspecting = false, mapping = null) {
      let frame = Number(slider.value);
      const other = !same(driver, layer);
      if (other) {
        // Inspecting an overlay on its own starts at the frame it was shown with, and leaving it goes back to the
        // background's frame. An overlay with the same order shares that number.
        const shared = paused && !driver.same_order ? paused.frame : frame;
        if (inspecting) {
          frame = layer.same_order ? shared : mapping?.[shared] ?? 0;
          paused = {layer: paused?.layer || driver, frame: shared};
        } else {
          frame = paused && same(paused.layer, layer) ? shared : 0;
          paused = null;
        }
      }
      driver = layer;
      slider.max = String((driver?.frames || 1) - 1);
      slider.value = String(frame);
      sliderControls.hidden = !driver?.sequence;
      ras.hidden = !driver?.sequence && !worldFor3D;
      if (other) watch("chosen", frame, driver);
      return Number(slider.value);
    },
    display(frame) {
      slider.value = String(frame);
      const time = frameTime(driver, frame);
      position.textContent = driver?.sequence ? (frame + 1) + " / " + driver.frames + (time && " · " + time) : "";
      sliderControls.title = nv.volumes.map(sharedRange).filter(Boolean).join("\n");
      ready(Boolean(driver));
      watch("shown", frame, driver);
    },
    pending() {
      if (this.playing) return;
      position.textContent = "Loading frame " + (Number(slider.value) + 1);
      ready(false);
    },
    failed() {
      sliderControls.title = "";
      position.textContent = "Frame " + (Number(slider.value) + 1) + " unavailable";
      watch("failed", Number(slider.value), driver);
    },
  };
}

function sharedRange({rangeSharedBy, hdr, robust_min: low, robust_max: high}) {
  // The server writes the range into every frame's header, unless it found no two different values.
  if (!rangeSharedBy || !(hdr?.cal_min < hdr?.cal_max && low < high)) return "";
  // Round to a fraction of the range, because a map's range starts just below its lowest value.
  const decimals = Math.min(100, Math.max(0, 3 - Math.floor(Math.log10(high - low))));
  return "Every frame of " + rangeSharedBy + " uses the display range "
    + [low, high].map(value => Number(value.toFixed(decimals))).join(" to ") + " (viewer-derived).";
}

function formatValue(value, volume) {
  // Single-precision data holds about seven digits. More would show the storage error of 0.1, not a measurement.
  const digits = volume.img instanceof Float64Array ? 15 : 7;
  return String(Number.isInteger(value) ? value : Number(value.toPrecision(digits)));
}

function positionInVolume(fraction) {
  // Rounding can put a position on the image's edge just outside it.
  const position = Array.from(fraction).slice(0, 3);
  const inside = position.every(value => value > -1e-4 && value < 1 + 1e-4);
  return inside ? position.map(value => Math.min(1, Math.max(0, value))) : null;
}

function voxelInLayer(volume, voxel) {
  return voxel.every((value, axis) => value >= 0 && value < volume.dimsRAS[axis + 1]);
}

function describeGrid({title, size, affine, units}) {
  // An image's grid in words: its size, where it starts in RAS, its voxel size, and which way its axes run.
  if (!affine) return title;
  const [r, a, s] = affine;
  const fmt = value => Number(value.toFixed(6));
  // Divide by the exact spacing. A rounded one makes an aligned image look tilted.
  const spacing = r.slice(0, 3).map((_, i) => Math.hypot(r[i], a[i], s[i]));
  const direction = affine.map(row => row.slice(0, 3).map((n, i) => fmt(n / spacing[i])).join(" "));
  return title + " · " + size.join(" × ") + (units ? " · " + units : "")
    + "\nOrigin RAS " + [r[3], a[3], s[3]].map(fmt).join(", ")
    + "\nSpacing " + spacing.map(fmt).join(", ") + "\nOrientation\n" + direction.join("\n");
}

function volumeGrid(title, volume) {
  // The same facts from the header that the browser received, for a page that is told no others. The header
  // does not say which units the file itself named.
  const {dims, affine} = volume.hdr;
  return {title, size: Array.from(dims).slice(1, 4), affine: Array.from(affine).slice(0, 3).map(row => Array.from(row))};
}

function createGridDetails() {
  // "Spatial geometry information", closed until it is asked for.
  const node = document.createElement("details");
  const summary = document.createElement("summary");
  summary.textContent = "Spatial geometry information";
  const text = document.createElement("pre");
  node.className = "grid-details";
  node.append(summary, text);
  return {node, text};
}

function gridDetails(layer) {
  const comparison = layer.comparison;
  if (!comparison) return "";
  const {differences, corner_delta_mm, crop_offset} = comparison;
  const lines = [];
  if (crop_offset) lines.push("Aligned crop at image voxel offset " + crop_offset.join(", ") + ".");
  if (differences.length) lines.push("Grid differences: " + differences.join(", ") + ".");
  if (crop_offset || differences.length) lines.push("Maximum corner difference: " + corner_delta_mm + " mm.");
  return lines.length ? "\n\n" + lines.join("\n") : "";
}

function gridWarning(layer, classification) {
  const differences = layer.comparison?.differences || [];
  if (!differences.length) return "";
  const type = layer.kind === "map" ? "quantitative map"
    : layer.kind === "mask" || (classification && !classification.sequence && classification.ordered.length <= 1)
      ? "mask" : "segmentation";
  const grids = differences.some(name => name !== "unspecified spatial units")
    ? "Image and " + type + " grids differ. " : "";
  const units = differences.includes("unspecified spatial units") ? "Spatial units are unspecified." : "";
  // Units alone leave nothing to look for that the grids do not show.
  return grids ? grids + (units && units + " ") + "Check alignment visually." : units;
}

function crosshairMoved(world, name, otherSpace = false) {
  const point = ["R", "A", "S"].map((axis, i) => axis + " " + Number(world[i].toFixed(2))).join(", ");
  return (otherSpace ? name + " declares a different coordinate space, so " + point + " does not apply."
    : point + " is outside " + name + ".") + " The crosshair is now at the center of this image.";
}

// Keep retrying a busy server for this long: another tab can be reading a large sequence.
const FRAME_BUSY_LIMIT_MS = 120000;

function createFrameRenderer(nv, displayed, readout,
    {loadStarted, displayLayers, referenceChanged, positionLost} = {}) {
  const colors = {image: "gray", mask: "red", labels: "warm", map: "viridis"};
  let generation = 0;
  let cancel = new AbortController();
  // The last crosshair position, with the subject, session and coordinate space it belongs to.
  let position = null, shown = null;
  let active = new Map();
  let reference;
  return {
    next({fresh = false} = {}) {
      const ticket = ++generation;
      // The server has one frame slot. A response that nobody reads would keep it occupied.
      cancel.abort();
      cancel = new AbortController();
      const {signal} = cancel;
      return {
        current: () => ticket === generation,
        async load(layer, url, background) {
          if (ticket !== generation) return null;
          const key = url + "|overlay=" + background;
          if (!fresh && active.has(key)) return active.get(key);
          loadStarted?.(layer);
          let bytes;
          try {
            const deadline = performance.now() + FRAME_BUSY_LIMIT_MS;
            for (let attempt = 1; bytes === undefined; attempt++) {
              const response = await viewerFetch(url, {signal});
              if (response.ok) {
                bytes = await response.arrayBuffer();
                break;
              }
              const error = await response.json();
              if (error.error !== "frame_busy" || performance.now() > deadline) {
                throw Object.assign(new Error(error.message), {code: error.error});
              }
              await new Promise(resolve => setTimeout(resolve, Math.min(40 * attempt, 200)));
              if (ticket !== generation) return null;
            }
          } catch (error) {
            if (ticket !== generation) return null;
            throw error;
          }
          if (ticket !== generation) return null;
          const role = layer.role || layer.kind;
          const discrete = role === "mask" || role === "labels";
          const volume = await niivue.NVImage.loadFromUrl({url: bytes, name: "volume.nii",
            colormap: colors[role], opacity: background ? 0.65 : 1,
            colorbarVisible: false, ignoreZeroVoxels: discrete});
          measureRange(volume, role !== "image", discrete);
          if (layer.sequence && !layer.saved_range && !discrete) volume.rangeSharedBy = layer.title || layer.name;
          // What the contrast controls start from. "full" is measured when they need it.
          let ranges = null;
          if (discrete) {
            setDisplayRange(volume, 0.5, Math.max(1, volume.global_max));
            // Its values are numbers of labels, and not more or less of anything (sheet.js).
            volume.hasLabels = true;
          } else {
            const {cal_min, cal_max} = volume.hdr;
            // Lowest first. NiiVue has its pairs the other way round for a file that scales its values by a
            // negative number.
            const ordered = (...pair) => pair.sort((a, b) => a - b);
            ranges = {opened: ordered(volume.cal_min, volume.cal_max),
              saved: Number.isFinite(cal_min) && Number.isFinite(cal_max) && cal_min < cal_max};
            if (role === "map") {
              keepFiniteMapMinimumVisible(volume);
              ranges.full = ordered(volume.global_min, volume.global_max);
              ranges.opened[0] = Math.min(ranges.opened[0], ranges.full[0]);
            }
          }
          const classification = layer.categorical || (layer.role && discrete)
            ? prepareCategorical(volume, layer.sequence) : null;
          return {key, volume, name: layer.title || layer.name, filename: layer.filename,
            kind: role, id: layer.id, space: layer.space, classification,
            gradient: colors[role], ranges, sequence: Boolean(layer.sequence), overlay: Boolean(background)};
        },
        commit(layers, savedWorld = null, scope = "") {
          if (ticket !== generation) return false;
          const volume = layers[0]?.volume;
          const [previous] = active.values();
          if (volume && previous?.id === layers[0].id && previous.volume !== volume && !layers[0].classification
              && !layers[0].toned) {
            // A new frame of the same layer keeps the contrast that the right mouse button set.
            // A page with contrast controls has set it already (applyTone in display.js).
            const {cal_min, cal_max, robust_min, robust_max} = previous.volume;
            if (cal_min !== robust_min || cal_max !== robust_max) Object.assign(volume, {cal_min, cal_max});
          }
          const sameScope = reference?.scope === scope;
          if (volume && referenceChanged) {
            const grid = [...volume.dimsRAS.slice(1, 4), ...volume.matRAS];
            if (!sameScope || grid.some((value, index) => value !== reference.grid[index])) {
              referenceChanged(volume);
            }
            reference = {grid, scope};
          }
          if (nv.volumes.length) {
            position = {...shown, world: Array.from(nv.frac2mm(nv.scene.crosshairPos, 0, true)).slice(0, 3)};
          }
          if (volume) shown = {scope, space: layers[0].space};
          if (layers[0]?.volume !== nv.volumes[0]) {
            for (const volume of nv.volumes.slice().reverse()) nv.removeVolume(volume);
          } else {
            // Keep the reference volume and the unchanged prefix of its overlay stack.
            const firstChanged = nv.volumes.findIndex((volume, i) => volume !== layers[i]?.volume);
            if (firstChanged >= 0) {
              for (const volume of nv.volumes.slice(firstChanged).reverse()) nv.removeVolume(volume);
            }
          }
          active = new Map(layers.map(layer => [layer.key, layer]));
          if (displayed) {
            displayed.clear();
            for (const layer of layers) displayed.set(layer.volume.id, layer);
          }
          displayLayers?.(layers);
          // NiiVue paints the first layer everywhere. A map on its own must stay empty where it has no value.
          nv.isAlphaClipDark = layers[0]?.kind === "map";
          for (const layer of layers.slice(nv.volumes.length)) nv.addVolume(layer.volume);
          const kept = savedWorld ? {...shown, world: savedWorld} : position;
          if (volume && kept?.scope === scope) {
            const otherSpace = kept.space !== shown.space;
            const location = otherSpace ? null : positionInVolume(nv.mm2frac(kept.world, 0, true));
            nv.scene.crosshairPos = location || [0.5, 0.5, 0.5];
            if (!location) positionLost?.(crosshairMoved(kept.world, layers[0].name, otherSpace));
          }
          nv.drawScene();
          if (layers.length) nv.createOnLocationChange();
          else if (readout) readout.textContent = "";
          return true;
        },
      };
    },
  };
}
