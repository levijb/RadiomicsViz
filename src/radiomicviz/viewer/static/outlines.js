"use strict";

// A mask or segmentation as outlines: in the slices, lines along the edges of the voxels that it would fill, and
// no fill, so that the tissue inside stays visible. The 3D view has no such lines and keeps the mask filled.

function createOutlines(viewer) {
  const gl = viewer.gl;
  // The layers to outline: {volume, width, opacity, color}, where color gives the RGB of a value of volume.img.
  let layers = [];
  // What the slices show of the overlays: all of them but the outlined ones. NiiVue keeps one picture of the
  // overlays for the slices and the 3D view alike, so the viewer makes a second one and hands it to the slices.
  let slices = null;
  // The lines of each slice, by what they depend on: the mask's values, the background's grid and the slice.
  const traced = new Map();
  const numbers = new WeakMap();
  let nextNumber = 0;
  const numberOf = values => {
    if (!numbers.has(values)) numbers.set(values, ++nextNumber);
    return numbers.get(values);
  };

  function composeSlices() {
    if (slices) gl.deleteTexture(slices);
    slices = null;
    const hidden = viewer.volumes.slice(1).filter(volume => layers.some(layer => layer.volume === volume));
    if (!hidden.length) return;
    const whole = [viewer.overlayTexture, viewer.overlayTextureID];
    const opacities = hidden.map(volume => volume._opacity);
    for (const volume of hidden) volume._opacity = 0;
    try {
      // Each overlay is blended at its own place in the stack, which also tells NiiVue where its colors are.
      viewer.volumes.forEach((volume, place) => {
        if (place) viewer.refreshLayers(volume, place);
      });
      slices = viewer.overlayTexture;
    } finally {
      hidden.forEach((volume, index) => { volume._opacity = opacities[index]; });
      [viewer.overlayTexture, viewer.overlayTextureID] = whole;
    }
  }

  // Every change of a layer goes through here, and NiiVue draws at the end of it.
  const update = viewer.updateGLVolume.bind(viewer);
  viewer.updateGLVolume = () => {
    const draw = viewer.drawScene;
    viewer.drawScene = () => {};
    try {
      update();
      composeSlices();
      // The 3D view reads the overlays from where NiiVue left its own picture of them.
      gl.activeTexture(gl.TEXTURE2);
      gl.bindTexture(gl.TEXTURE_3D, viewer.overlayTexture);
    } finally {
      viewer.drawScene = draw;
    }
    viewer.drawScene();
  };

  function reader(volume) {
    // Gives the value of volume.img at a place in world space, or 0 outside the volume's grid.
    const rows = volume.hdr.affine, size = volume.hdr.dims.slice(1, 4);
    const [a, b, c, d, e, f, g, h, i] = [0, 1, 2].flatMap(row => rows[row].slice(0, 3));
    const det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g);
    const inverse = [[e * i - f * h, c * h - b * i, b * f - c * e], [f * g - d * i, a * i - c * g, c * d - a * f],
      [d * h - e * g, b * g - a * h, a * e - b * d]].map(row => row.map(value => value / det));
    const origin = [rows[0][3], rows[1][3], rows[2][3]];
    return (x, y, z) => {
      const place = [x - origin[0], y - origin[1], z - origin[2]];
      const [column, row, slice] = inverse.map(line =>
        Math.round(line[0] * place[0] + line[1] * place[1] + line[2] * place[2]));
      if (column < 0 || row < 0 || slice < 0 || column >= size[0] || row >= size[1] || slice >= size[2]) return 0;
      return volume.img[column + size[0] * (row + size[1] * slice)];
    };
  }

  // The background's voxel axes that a pane shows across and up, and the one that it looks along.
  const axesOf = kind => (kind === viewer.sliceTypeAxial ? [0, 1, 2] : kind === viewer.sliceTypeCoronal ? [0, 2, 1]
    : [1, 2, 0]);

  function trace(mask, kind, slice) {
    // The lines around each value of the mask in one slice of the background, as paths between the corners
    // of the background's voxels: (column, row). NiiVue fills a background voxel with the mask's value at its
    // center, so these lines surround what Filled would paint, whatever the two grids are.
    const [across, up, through] = axesOf(kind);
    const size = viewer.volumes[0].dimsRAS.slice(1, 4);
    const columns = size[across], rows = size[up];
    const share = [0, 0, 0];
    share[through] = (slice + 0.5) / size[through];
    const center = (column, row) => {
      share[across] = (column + 0.5) / columns;
      share[up] = (row + 0.5) / rows;
      return viewer.frac2mm(share, 0, true);
    };
    const first = center(0, 0), right = center(1, 0), above = center(0, 1);
    const read = reader(mask);
    const values = new Int32Array(columns * rows);
    for (let row = 0; row < rows; row++) {
      for (let column = 0; column < columns; column++) {
        values[row * columns + column] = read(...[0, 1, 2].map(axis =>
          first[axis] + column * (right[axis] - first[axis]) + row * (above[axis] - first[axis])));
      }
    }
    const value = (column, row) => (column < 0 || row < 0 || column >= columns || row >= rows ? 0
      : values[row * columns + column]);
    const paths = new Map();
    for (let row = 0; row < rows; row++) {
      for (let column = 0; column < columns; column++) {
        const here = values[row * columns + column];
        if (!here) continue;
        let path = paths.get(here);
        const line = (fromColumn, fromRow, toColumn, toRow) => {
          if (!path) paths.set(here, path = new Path2D());
          path.moveTo(fromColumn, fromRow);
          path.lineTo(toColumn, toRow);
        };
        if (value(column - 1, row) !== here) line(column, row, column, row + 1);
        if (value(column + 1, row) !== here) line(column + 1, row, column + 1, row + 1);
        if (value(column, row - 1) !== here) line(column, row, column + 1, row);
        if (value(column, row + 1) !== here) line(column, row + 1, column + 1, row + 1);
      }
    }
    return paths;
  }

  return viewer.outlines = {
    // The overlays as the slices show them, or null if they show them all.
    get slices() { return slices; },
    set(next) {
      const before = layers.map(layer => layer.volume);
      if (!before.length && !next.length) return;
      layers = next;
      if (!layers.length) traced.clear();
      // Another set of masks changes what the slices show of the overlays. A width or a color only the lines.
      const changed = before.length !== next.length || next.some((layer, index) => layer.volume !== before[index]);
      if (changed) viewer.updateGLVolume();
      else viewer.drawScene();
    },
    // Draw the lines of one slice pane. The context is clipped to the pane.
    draw(context, tile, dpr) {
      // A key can put every overlay away for a moment (shortcuts.js).
      if (!layers.length || viewer.overlaysHidden) return;
      const kind = tile.axCorSag;
      const [across, up, through] = axesOf(kind);
      const background = viewer.volumes[0];
      const size = background.dimsRAS.slice(1, 4);
      // The slice on display holds the crosshair. A graphics card reads a position to 1/256 of a voxel,
      // so one that lies a rounding error below a voxel's edge belongs to the voxel above.
      const slice = Math.min(size[through] - 1, Math.max(0, Math.floor(tile.sliceFrac * size[through] + 1 / 512)));
      // Where the corners of the slice's voxels lie on the screen.
      const [left, top, width, height] = tile.leftTopWidthHeight;
      const share = [0, 0, 0];
      share[through] = tile.sliceFrac;
      const corner = (column, row) => {
        share[across] = column / size[across];
        share[up] = row / size[up];
        const [u, v] = viewer.swizzleVec3MM(viewer.frac2mm(share, 0, true), kind);
        return [left + (u - tile.leftTopMM[0]) / tile.fovMM[0] * width,
          top + (1 - (v - tile.leftTopMM[1]) / tile.fovMM[1]) * height];
      };
      const grid = background.dimsRAS.join() + ":" + background.matRAS.join();
      const start = corner(0, 0), right = corner(1, 0), above = corner(0, 1);
      const onScreen = new DOMMatrix([right[0] - start[0], right[1] - start[1], above[0] - start[0],
        above[1] - start[1], start[0], start[1]]);
      context.save();
      context.lineCap = context.lineJoin = "round";
      for (const layer of layers) {
        const key = [numberOf(layer.volume.img), kind, slice, grid].join(":");
        const paths = traced.get(key) || trace(layer.volume, kind, slice);
        // The slices that were drawn last are at the end. A sheet of slices needs all of its own again and again.
        traced.delete(key);
        traced.set(key, paths);
        while (traced.size > 64 * layers.length) traced.delete(traced.keys().next().value);
        context.lineWidth = layer.width * dpr;
        context.globalAlpha = layer.opacity;
        for (const [value, path] of paths) {
          const shown = new Path2D();
          shown.addPath(path, onScreen);
          context.strokeStyle = "rgb(" + layer.color(value).join(",") + ")";
          context.stroke(shown);
        }
      }
      context.restore();
    },
  };
}

let nextOutlineControls = 0;

function createOutlineControls(changed) {
  // "Filled" or "Outline" for one mask, with the width of its lines. show() binds them to the layer's settings.
  // `pair` holds the two buttons, for the line that shows or hides the layer, and `node` the width.
  const number = ++nextOutlineControls;
  const node = document.createElement("div");
  node.className = "outline-style";
  const pair = document.createElement("span");
  pair.className = "tone-pair outline-choice";
  pair.setAttribute("role", "group");
  const [filled, outline] = ["Filled", "Outline"].map(text => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = text;
    return button;
  });
  outline.title = "Lines along the edges in the slices. The 3D view stays filled.";
  pair.append(filled, outline);
  pair.hidden = node.hidden = true;
  const widthRow = document.createElement("label");
  widthRow.htmlFor = "outline-width-" + number;
  widthRow.textContent = "Line width";
  const range = document.createElement("span");
  range.className = "results-range";
  const width = Object.assign(document.createElement("input"),
    {type: "range", min: "1", max: "5", step: "0.5", id: widthRow.htmlFor});
  const amount = document.createElement("output");
  range.append(width, amount);
  widthRow.append(range);
  node.append(widthRow);
  let style;

  function refresh() {
    const on = Boolean(style.outline);
    filled.setAttribute("aria-pressed", String(!on));
    outline.setAttribute("aria-pressed", String(on));
    // The width has a line of its own, which a filled mask does not need.
    node.hidden = !on;
    width.value = String(style.outlineWidth ?? 2);
    amount.value = width.valueAsNumber + " px";
  }
  function choose(on) {
    style.outline = on;
    refresh();
    changed(true);
  }
  filled.addEventListener("click", () => choose(false));
  outline.addEventListener("click", () => choose(true));
  width.addEventListener("input", () => {
    style.outlineWidth = width.valueAsNumber;
    refresh();
    changed(false);
  });
  width.addEventListener("change", () => changed(true));

  return {
    node, pair,
    // `style` holds outline (true or false) and outlineWidth in pixels. `name` is the layer's, for the labels.
    show(settings, name) {
      style = settings;
      pair.hidden = false;
      pair.setAttribute("aria-label", name + " style");
      width.setAttribute("aria-label", name + " line width");
      refresh();
    },
    hide() {
      node.hidden = pair.hidden = true;
    },
  };
}
