"use strict";

const labelTextureWidth = 2048;
// Niivue's scalar shader clamps samples to at least 2/256. Reserve the
// texels on either side of that point for transparency, even at full width.
const firstColorSlot = 17;
const maxColorSlots = labelTextureWidth - firstColorSlot;
const seriesLevels = 47;
const seriesAddressSpace = seriesLevels ** 3;
const minSeriesLabel = -32768;
const maxSeriesLabel = 65535;
const solids = [
  ["red", "Red", [232, 57, 61]], ["orange", "Orange", [245, 132, 35]],
  ["yellow", "Yellow", [249, 220, 48]], ["green", "Green", [57, 191, 93]],
  ["cyan", "Cyan", [53, 213, 218]], ["blue", "Blue", [106, 161, 255]],
  ["purple", "Purple", [141, 76, 224]], ["magenta", "Magenta", [222, 58, 197]],
  ["coral", "Coral", [245, 112, 96]], ["amber", "Amber", [255, 191, 82]],
  ["violet", "Violet", [184, 144, 250]], ["mint", "Mint", [98, 224, 151]],
  ["rose", "Rose", [240, 121, 184]], ["white", "White", [255, 255, 255]],
  ["black", "Black", [0, 0, 0]], ["lime", "Lime", [177, 231, 54]],
  ["teal", "Teal", [15, 142, 147]], ["navy", "Navy", [32, 55, 131]],
  ["indigo", "Indigo", [84, 83, 182]], ["maroon", "Maroon", [129, 37, 59]],
  ["olive", "Olive", [138, 140, 50]], ["pink", "Pink", [250, 174, 218]],
  ["brown", "Brown", [153, 96, 64]], ["silver", "Silver", [182, 193, 206]],
];
const initialSolidIds = ["coral", "cyan", "amber", "violet", "mint", "rose", "blue"];
const solidDefaults = [...initialSolidIds, ...solids.map(([id]) => id).filter(id => !initialSolidIds.includes(id))];
const atlasColors = [[245, 112, 96], [53, 213, 218], [255, 191, 82], [184, 144, 250],
  [98, 224, 151], [240, 121, 184], [106, 161, 255]];
const categories = [
  ["atlas", "Atlas", atlasColors, {offset: 36, step: 4, stride: 7919, start: 21409}],
  ["contrast", "High contrast", [[37, 198, 255], [252, 122, 36], [220, 108, 253], [235, 234, 81], [32, 220, 130], [245, 111, 135]],
    {offset: 11, step: 5, stride: 18373, start: 57618}],
  ["pastel", "Pastel", [[117, 219, 196], [244, 170, 165], [196, 184, 255], [250, 218, 138], [147, 195, 250], [245, 176, 217]],
    {offset: 110, step: 3, stride: 34961, start: 8081}],
].map(([id, name, colors, series]) => ({
  id: "labels-" + id, name: "By label · " + name, colors, series, ranks: distinctPalette(colors),
}));
const ramps = [
  ["gray", "Gray"], ["green", "Green"], ["warm", "Warm"], ["viridis", "Viridis"],
  ["plasma", "Plasma"], ["inferno", "Inferno"], ["red", "Red"], ["magma", "Magma"],
  ["cividis", "Cividis"], ["turbo", "Turbo"], ["cool", "Cool"], ["blue", "Blue"],
];
function cubeCoordinates(index, levels) {
  return [index % levels, Math.floor(index / levels) % levels, Math.floor(index / (levels * levels))];
}

function paletteColor(palette, rank) {
  const hue = ((rank * 137.508 + palette[0][0]) % 360) / 60;
  const low = (rank % 3) * 0.075 + 0.22;
  const saturation = 0.93 - low;
  const mid = saturation * (1 - Math.abs(hue % 2 - 1));
  const rgb = [[saturation, mid, 0], [mid, saturation, 0], [0, saturation, mid],
    [0, mid, saturation], [mid, 0, saturation], [saturation, 0, mid]][Math.floor(hue)];
  return rgb.map(value => Math.round((value + low) * 255));
}

function distinctPalette(preset) {
  // Space generated RGB channel values eight levels apart to leave room for
  // rounding when the viewer blends them with the background.
  const step = 8, levels = 32;
  const ranks = [...preset];
  const used = new Set(preset.map(rgb => rgb.join(",")));
  let fallback = 0;
  function available(rgb) {
    return !used.has(rgb.join(",")) && preset.every(anchor =>
      Math.max(...anchor.map((value, channel) => Math.abs(value - rgb[channel]))) >= step / 2);
  }
  for (let rank = ranks.length; rank < maxColorSlots; rank++) {
    let rgb = paletteColor(preset, rank).map(channel => Math.min(levels - 1, Math.round(channel / step)) * step);
    while (!available(rgb)) {
      // The odd stride visits every cell of the power-of-two cube exactly once.
      fallback = (fallback + 5617) % (levels ** 3);
      rgb = cubeCoordinates(fallback, levels).map(level => level * step);
    }
    ranks.push(rgb);
    used.add(rgb.join(","));
  }
  return ranks;
}

function sequenceColor({offset, step, stride, start}, id) {
  // The 47³ lattice covers the whole signed/unsigned 16-bit label domain.
  // Each stride is coprime to 47, so the permutation cannot collide. The
  // assignment needs neither frame history nor a scan of the remaining frames.
  const slot = ((id - minSeriesLabel) * stride + start) % seriesAddressSpace;
  return cubeCoordinates(slot, seriesLevels).map(level => offset + level * step);
}

function prepareCategorical(volume, sequence) {
  const original = volume.img;
  const {scl_slope: storedSlope, scl_inter: storedIntercept} = volume.hdr;
  const slope = Number.isFinite(storedSlope) && storedSlope !== 0 ? storedSlope : 1;
  const intercept = Number.isFinite(storedIntercept) ? storedIntercept : 0;
  const ids = new Set();
  let overflow = false;
  for (const raw of original) {
    const value = raw * slope + intercept;
    if (!Number.isInteger(value) || Math.abs(value) > 2 ** 24
        || (sequence && (value < minSeriesLabel || value > maxSeriesLabel))) {
      throw new Error("This categorical layer contains unsupported values. Use Quantitative map for continuous data.");
    }
    if (value === 0 || overflow) continue;
    if (ids.size === maxColorSlots && !ids.has(value)) overflow = true;
    else ids.add(value);
  }
  const ordered = [...ids].sort((a, b) => a - b);
  const slots = new Map(ordered.map((value, i) => [value, firstColorSlot + i]));
  // The LUT is dense in display indices, never in the largest original label ID.
  // Keep the original typed array for getValue, the source of voxel and zone readouts.
  const compact = overflow || firstColorSlot + ordered.length <= 256;
  const display = compact ? new Uint8Array(original.length) : new Uint16Array(original.length);
  for (let i = 0; i < original.length; i++) {
    const value = original[i] * slope + intercept;
    if (value !== 0) display[i] = overflow ? firstColorSlot : slots.get(value);
  }
  const getValue = volume.getValue.bind(volume);
  volume.getValue = (...voxel) => {
    const active = volume.img;
    volume.img = original;
    volume.hdr.scl_slope = storedSlope;
    volume.hdr.scl_inter = storedIntercept;
    try { return getValue(...voxel); }
    finally {
      volume.img = active;
      volume.hdr.scl_slope = 1;
      volume.hdr.scl_inter = 0;
    }
  };
  volume.img = display;
  volume.hdr.datatypeCode = compact ? 2 : 512; // NIfTI DT_UINT8 / DT_UINT16
  volume.hdr.numBitsPerVoxel = compact ? 8 : 16;
  volume.hdr.scl_slope = 1;
  volume.hdr.scl_inter = 0;
  return {ordered, slots, sequence, overflow};
}

function labelColor(info, option, id, rank) {
  if (!option.ranks) return option.colors[0];
  return info.sequence ? sequenceColor(option.series, id) : option.ranks[rank];
}

function colorChoices(nv, item, ordinal = 0) {
  const info = item.classification;
  if (info) {
    const single = solids.map(([id, name, rgb]) => ({id: "solid-" + id, name: "Solid color · " + name, colors: [rgb]}));
    const categorical = info.overflow ? [] : categories.map(option => ({
      ...option, preview: info.ordered.slice(0, 5).map((id, rank) => labelColor(info, option, id, rank)),
    }));
    const preferred = !info.overflow && (info.sequence || info.ordered.length > 1)
      ? categorical[0] : single.find(option => option.id === "solid-" + solidDefaults[ordinal % solidDefaults.length]);
    return {
      choices: [...categorical, ...single],
      fallback: preferred.id,
      notice: info.overflow ? "By label supports up to 2,031 foreground IDs per volume or frame. "
        + "This layer exceeds the limit and is shown in a solid color." : "",
    };
  }
  return {
    choices: ramps.map(([id, name]) => ({id, name, gradient: nv.colormap(id)})),
    fallback: item.role === "image" ? "gray" : "viridis",
  };
}

function rgbText(color) {
  return "rgb(" + color.join(",") + ")";
}

function paintPreview(option) {
  const preview = document.createElement("canvas");
  const rgb = option.preview?.length ? option.preview : option.colors;
  preview.width = rgb?.length === 1 ? 13 : 40;
  preview.height = 13;
  preview.className = "color-preview";
  preview.setAttribute("aria-hidden", "true");
  const ctx = preview.getContext("2d");
  if (rgb) {
    const count = Math.min(rgb.length, 5);
    for (let i = 0; i < count; i++) {
      ctx.fillStyle = rgbText(rgb[i]);
      ctx.fillRect(Math.floor(i * preview.width / count), 0, Math.ceil(preview.width / count), preview.height);
    }
  } else {
    for (let i = 0; i < preview.width; i++) {
      const at = Math.round(255 * i / (preview.width - 1)) * 4;
      ctx.fillStyle = rgbText(Array.from(option.gradient.slice(at, at + 3)));
      ctx.fillRect(i, 0, 1, preview.height);
    }
  }
  return preview;
}

let nextColorMenu = 0;

function colorMenu(host, title, config, selected, choose) {
  const menu = document.createElement("div");
  const trigger = document.createElement("button");
  const list = document.createElement("div");
  menu.className = "color-menu";
  trigger.type = "button";
  trigger.className = "select-trigger color-trigger";
  list.className = "viewer-popup color-options";
  list.id = "layer-colors-" + ++nextColorMenu;
  list.setAttribute("popover", "auto");
  list.setAttribute("role", "group");
  trigger.setAttribute("popovertarget", list.id);

  function show(value) {
    const option = config.choices.find(choice => choice.id === value);
    trigger.replaceChildren(paintPreview(option), document.createTextNode(option.name));
    trigger.setAttribute("aria-label", title + " color: " + option.name);
    for (const button of list.children) button.setAttribute("aria-pressed", String(button.value === value));
  }
  function listChoices() {
    const focused = list.contains(document.activeElement) ? document.activeElement.value : null;
    list.replaceChildren(...config.choices.map(option => {
      const button = document.createElement("button");
      button.type = "button";
      button.value = option.id;
      button.append(paintPreview(option), document.createTextNode(option.name));
      button.addEventListener("click", () => {
        choose(option.id);
        show(option.id);
        list.hidePopover();
        trigger.focus();
      });
      return button;
    }));
    if (focused !== null) [...list.children].find(button => button.value === focused)?.focus();
  }
  const notice = document.createElement("p");
  notice.className = "color-notice";
  notice.setAttribute("role", "status");
  menu.append(trigger, list);
  bindViewerPopup(trigger, list, () => list.querySelector('[aria-pressed="true"]'));
  host.replaceChildren(menu);

  // The same menu serves every frame, so a new volume does not close it or move the focus.
  function update(next, value, name = title) {
    title = name;
    list.setAttribute("aria-label", title + " colors");
    const changed = JSON.stringify(next.choices) !== JSON.stringify(config.choices);
    config = next;
    if (changed || !list.children.length) listChoices();
    show(value);
    notice.textContent = config.notice || "";
    if (config.notice) host.append(notice);
    else notice.remove();
  }
  update(config, selected);
  return update;
}

function applyColor(item, config, value) {
  const option = config.choices.find(choice => choice.id === value);
  const volume = item.volume;
  const info = item.classification;
  if (!info) {
    if (volume.colormap !== value) {
      // Changing the gradient recalculates Niivue's display window, which does not depend on it.
      const {cal_min, cal_max, robust_min, robust_max} = volume;
      volume.setColormap(value);
      Object.assign(volume, {cal_min, cal_max, robust_min, robust_max});
    }
    return null;
  }
  const colors = info.overflow ? [option.colors[0]] : info.ordered.map((id, rank) => labelColor(info, option, id, rank));
  // A power-of-two width places every display index at an exact texel center.
  const width = 2 ** Math.ceil(Math.log2(firstColorSlot + colors.length));
  const lut = {R: new Uint8Array(width), G: new Uint8Array(width),
    B: new Uint8Array(width), A: new Uint8Array(width)};
  colors.forEach(([r, g, b], rank) => {
    const i = firstColorSlot + rank;
    lut.R[i] = r;
    lut.G[i] = g;
    lut.B[i] = b;
    lut.A[i] = 255;
  });
  volume.setColormapLabel(lut);
  return info.overflow ? () => colors[0] : id => colors[info.slots.get(id) - firstColorSlot];
}

function labelLegend(host, item, color, recorded = {}) {
  host.replaceChildren();
  const {ordered, slots, overflow} = item.classification;
  if (!ordered.length) {
    host.textContent = "Empty mask · no foreground in this volume or frame.";
    return;
  }
  const ids = new Set([...Object.keys(recorded).map(Number).filter(id => slots.has(id)), ...ordered]);
  for (const id of [...ids].slice(0, 12)) {
    const chip = document.createElement("span");
    chip.className = "label-chip";
    const preview = paintPreview({colors: [color(id)]});
    chip.append(preview, document.createTextNode(String(id) + (recorded[id] ? " " + recorded[id] : "")));
    host.append(chip);
  }
  if (overflow || ids.size > 12) host.append(document.createTextNode(" More labels in voxel readout."));
}
