"use strict";

// How a scan or a quantitative map is painted. A layer's "tone" holds what the user chose:
//   range: [low, high]   the values that get the first and the last color (absent: the range the layer opened with)
//   threshold: {on, value, fade}   for a map: values at or below it are not painted, or fade out towards zero
//   negative: true   with a threshold: values below zero get a gradient of their own, on the same scale mirrored
// Nothing here changes a voxel or a readout. Every range it offers is viewer-derived.

function justBelow(value) {
  // The shader compares in single precision. This is far enough below to stay below there.
  return Math.fround(value - Math.max(1, Math.abs(value)) * 1e-6);
}

function justAbove(value) {
  return Math.fround(value + Math.max(1, Math.abs(value)) * 1e-6);
}

function fullRange(item) {
  // The lowest and highest finite value. NiiVue measures only the central half of an image.
  const ranges = item.ranges;
  if (!ranges.full) {
    const values = item.volume.img;
    let low = Infinity, high = -Infinity;
    for (let index = 0; index < values.length; index++) {
      const value = values[index];
      if (value < low && value !== -Infinity) low = value;
      if (value > high && value !== Infinity) high = value;
    }
    ranges.full = [low, high].map(value => item.volume.intensityRaw2Scaled(value)).sort((a, b) => a - b);
  }
  return ranges.full;
}

function toneAdjustable(item) {
  // A layer with one value, or with none, has no contrast to set.
  if (!item?.ranges) return false;
  const [low, high] = fullRange(item);
  return Number.isFinite(low) && Number.isFinite(high) && low < high;
}

function measuredRange(item) {
  // The viewer's own range: the 2nd to 98th percentile, and for a map from its lowest value.
  const ranges = item.ranges;
  if (!ranges.saved || item.volume.rangeSharedBy) return ranges.opened;
  if (!ranges.measured) {
    // The file saves a range, which NiiVue would use instead of measuring one.
    const volume = item.volume, header = volume.hdr;
    const kept = {cal_min: volume.cal_min, cal_max: volume.cal_max, robust_min: volume.robust_min,
      robust_max: volume.robust_max, global_min: volume.global_min, global_max: volume.global_max,
      ignoreZeroVoxels: volume.ignoreZeroVoxels};
    const saved = [header.cal_min, header.cal_max];
    header.cal_min = header.cal_max = 0;
    try {
      // As when the layer opened: a map's whole grid, and the central half of an image.
      if (item.kind === "map") measureRange(volume, true);
      else volume.calMinMax();
      const low = item.kind === "map" ? Math.min(volume.global_min, volume.robust_min) : volume.robust_min;
      ranges.measured = low < volume.robust_max ? [low, volume.robust_max] : fullRange(item);
    } finally {
      [header.cal_min, header.cal_max] = saved;
      Object.assign(volume, kept);
    }
  }
  return ranges.measured;
}

function negativeGradient(gradient) {
  return gradient === "cool" || gradient === "blue" ? "warm" : "cool";
}

function toneLook(nv, item, tone = {}) {
  // What the tone means for this layer, in the terms that toneColor and applyTone share.
  const [low, high] = tone.range || item.ranges.opened;
  const map = item.kind === "map";
  const threshold = map && tone.threshold?.on
    ? {value: Math.max(0, tone.threshold.value || 0), fade: tone.threshold.fade !== false} : null;
  const negative = Boolean(threshold && tone.negative);
  return {
    low, high, threshold, negative, map,
    colors: nv.colormap(item.gradient),
    negativeColors: negative ? nv.colormap(negativeGradient(item.gradient)) : null,
  };
}

function rampColor(colors, position) {
  // NiiVue keeps a gradient's first two colors for values that it does not paint.
  const at = Math.max(2, Math.round(255 * Math.min(1, Math.max(0, position)))) * 4;
  return [colors[at], colors[at + 1], colors[at + 2]];
}

function toneColor(look, value) {
  // The color and opacity (0 to 1) that a value is painted with, or null if it is not painted.
  if (!Number.isFinite(value)) return null;
  const {low, high, threshold} = look;
  const span = high - low;
  if (!threshold) {
    // A scan's values at or below the range get the gradient's very first color.
    if (!look.map && value <= low) return [look.colors[0], look.colors[1], look.colors[2], 1];
    return [...rampColor(look.colors, (value - low) / span), 1];
  }
  const size = Math.abs(value);
  if (value <= 0 && !(look.negative && value < 0)) return null;
  let opacity = 1;
  if (threshold.fade) {
    if (size < threshold.value) opacity = (size / threshold.value) ** 2;
  } else if (size <= threshold.value) return null;
  return [...rampColor(value > 0 ? look.colors : look.negativeColors, (size - low) / span), opacity];
}

function toneTable(colors, from, to, low, high) {
  // A gradient for NiiVue whose 256 colors cover the values from..to, where the layer's own gradient
  // covers low..high. The first color is for what is not painted.
  const table = {R: [], G: [], B: [], A: [], I: []};
  for (let index = 0; index < 256; index++) {
    const value = from + (index + 0.5) / 256 * (to - from);
    const at = Math.max(2, Math.round(255 * Math.min(1, Math.max(0, (value - low) / (high - low))))) * 4;
    table.R.push(colors[at]);
    table.G.push(colors[at + 1]);
    table.B.push(colors[at + 2]);
    table.A.push(index ? Math.max(1, colors[at + 3]) : 0);
    table.I.push(index);
  }
  return table;
}

function applyTone(nv, item, tone) {
  // Set NiiVue's display fields for the layer. The caller redraws.
  const volume = item.volume, look = toneLook(nv, item, tone);
  const {low, high, threshold} = look;
  let gradient = item.gradient, negative = "", type = 0, start = low, end = high, table = null;
  if (look.map) {
    const own = "rvz-tone-" + item.id;
    if (!threshold) {
      // Every finite value is painted. Those below the range get its first color.
      const lowest = Math.min(fullRange(item)[0], low);
      start = justBelow(lowest);
      end = Math.max(high, justAbove(start));
      if (low > lowest) table = [start, end];
    } else {
      // NiiVue fades between zero and the threshold, and counts the colors from zero when it does.
      type = threshold.fade ? 1 : 0;
      start = threshold.value;
      end = Math.max(high, justAbove(start));
      table = [threshold.fade ? 0 : start, end];
    }
    if (table) {
      gradient = own;
      nv.addColormap(own, toneTable(look.colors, ...table, low, high));
      if (look.negative) {
        // NiiVue reads this one by distance from zero.
        negative = own + "-negative";
        nv.addColormap(negative, toneTable(look.negativeColors, ...table, low, high));
      }
    }
  }
  if (volume.colormap !== gradient) setGradient(volume, gradient);
  volume.colormapNegative = negative;
  volume.colormapType = type;
  volume.cal_min = start;
  volume.cal_max = end;
  volume.cal_minNeg = negative ? -end : NaN;
  volume.cal_maxNeg = negative ? -start : NaN;
  return look;
}

function formatTone(value, span) {
  // Round to a fraction of the range on display.
  if (!Number.isFinite(value)) return "";
  const decimals = span > 0 ? Math.min(12, Math.max(0, 3 - Math.floor(Math.log10(span)))) : 6;
  return String(Number(value.toFixed(decimals)));
}

function formatScaleMark(value, span) {
  // The color bar has room for about seven characters.
  const text = formatTone(value, span);
  return text.length > 7 ? value.toExponential(1).replace("e+", "e") : text;
}

function paintTone(canvas, look, from, to, vertical) {
  // Draw the colors of the values from..to, over the canvas's own background. Unpainted values stay empty.
  const length = Math.max(2, Math.round((vertical ? canvas.clientHeight : canvas.clientWidth) * devicePixelRatio));
  canvas.width = vertical ? 1 : length;
  canvas.height = vertical ? length : 1;
  const context = canvas.getContext("2d");
  const image = context.createImageData(canvas.width, canvas.height);
  for (let index = 0; index < length; index++) {
    const share = (index + 0.5) / length;
    const color = toneColor(look, vertical ? to - share * (to - from) : from + share * (to - from));
    if (color) image.data.set([color[0], color[1], color[2], Math.round(255 * color[3])], index * 4);
  }
  context.putImageData(image, 0, 0);
}

let nextToneControls = 0;

function createToneControls({nv, changed, lock = null}) {
  // Contrast for a scan or a map, and a threshold for a map. show() binds them to the volume on display.
  const number = ++nextToneControls;
  const node = document.createElement("div");
  node.className = "tone";
  const make = (tag, className, text) => {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text) element.textContent = text;
    return element;
  };
  const button = (text, title) => {
    const element = make("button", "", text);
    element.type = "button";
    element.title = title;
    element.setAttribute("aria-pressed", "false");
    return element;
  };
  const slider = () => Object.assign(make("input"), {type: "range", min: "0", max: "1000", step: "1"});
  const field = id => Object.assign(make("input", "tone-number"), {type: "number", step: "any", id});

  const heading = make("div", "tone-row");
  const title = make("span", "tone-title", "Contrast");
  const locked = lock && button("Lock", "Keep this range when you choose another map");
  if (locked) locked.classList.add("tone-lock");
  heading.append(title, ...(locked ? [locked] : []));
  const track = make("div", "tone-track");
  const colors = make("canvas");
  colors.setAttribute("aria-hidden", "true");
  const lowHandle = slider(), highHandle = slider();
  track.append(colors, lowHandle, highHandle);
  const lowField = field("tone-low-" + number), highField = field("tone-high-" + number);
  const values = make("div", "tone-row");
  const lowLabel = Object.assign(make("label", "", "Low"), {htmlFor: lowField.id});
  const highLabel = Object.assign(make("label", "", "High"), {htmlFor: highField.id});
  values.append(lowLabel, lowField, highLabel, highField);
  const presets = make("div", "tone-row tone-presets");
  const auto = button("Auto", ""), full = button("Full", ""), reset = button("Reset", "The range this layer opened with");
  reset.removeAttribute("aria-pressed");
  presets.append(auto, full, reset);
  const contrast = [heading, track, values, presets];

  const cut = make("div", "tone-threshold");
  const cutToggle = make("label", "results-check");
  const cutOn = Object.assign(make("input"), {type: "checkbox"});
  cutToggle.append(cutOn, document.createTextNode("Threshold"));
  const cutRow = make("div", "results-range");
  const cutHandle = Object.assign(make("input"), {type: "range", min: "0", step: "any"});
  const cutField = Object.assign(make("input", "tone-number"), {type: "number", step: "any", min: "0"});
  cutRow.append(cutHandle, cutField);
  const modes = make("div", "tone-row");
  const fade = button("Fade", "Values below the threshold fade out towards zero");
  const hide = button("Hide", "Values at or below the threshold are not painted");
  const pair = make("span", "tone-pair");
  pair.setAttribute("role", "group");
  pair.append(fade, hide);
  modes.append(make("span", "tone-title", "Values below"), pair);
  const negativeToggle = make("label", "results-check");
  const negativeOn = Object.assign(make("input"), {type: "checkbox"});
  const negativePreview = make("canvas", "color-preview");
  negativePreview.setAttribute("aria-hidden", "true");
  negativePreview.width = 40;
  negativePreview.height = 13;
  negativeToggle.append(negativeOn, document.createTextNode("Own colors for negatives"), negativePreview);
  cut.append(cutToggle, cutRow, modes, negativeToggle);
  node.append(...contrast, cut);

  let item, tone, name = "", look, span = [0, 1];
  const fromHandle = handle => span[0] + handle.valueAsNumber / 1000 * (span[1] - span[0]);
  const toHandle = value => String(Math.round(1000 * Math.min(1, Math.max(0, (value - span[0]) / (span[1] - span[0])))));
  const same = (a, b) => Math.abs(a[0] - b[0]) + Math.abs(a[1] - b[1]) <= 1e-9 * (span[1] - span[0]);
  const range = () => tone.range || item.ranges.opened;

  function refresh() {
    // Show the tone. Nothing here changes it.
    const [low, high] = range();
    const width = span[1] - span[0];
    lowHandle.value = toHandle(low);
    highHandle.value = toHandle(high);
    // The upper handle lies on top. In the right half the lower one does, so that two handles
    // at one end can always be pulled apart.
    lowHandle.classList.toggle("is-above", lowHandle.valueAsNumber > 500);
    lowField.value = formatTone(low, width);
    highField.value = formatTone(high, width);
    lowHandle.setAttribute("aria-valuetext", lowField.value);
    highHandle.setAttribute("aria-valuetext", highField.value);
    full.setAttribute("aria-pressed", String(same([low, high], span)));
    const measured = item.ranges.saved && !item.volume.rangeSharedBy ? item.ranges.measured : item.ranges.opened;
    auto.setAttribute("aria-pressed", String(Boolean(measured) && same([low, high], measured)));
    if (locked) {
      const on = Boolean(lock.get());
      locked.setAttribute("aria-pressed", String(on));
      locked.textContent = on ? "Locked" : "Lock";
    }
    const threshold = tone.threshold || {};
    const on = Boolean(threshold.on), fading = threshold.fade !== false;
    cutOn.checked = on;
    cutHandle.value = String(threshold.value || 0);
    cutField.value = formatTone(threshold.value || 0, Number(cutHandle.max));
    fade.setAttribute("aria-pressed", String(fading));
    hide.setAttribute("aria-pressed", String(!fading));
    negativeOn.checked = Boolean(tone.negative);
    for (const control of [cutHandle, cutField, fade, hide, negativeOn]) control.disabled = !on;
    paintTone(colors, look, span[0], span[1], false);
  }

  function update(save = true) {
    look = applyTone(nv, item, tone);
    if (lock?.get() && item.kind === "map") lock.set([...range()]);
    refresh();
    changed({save});
  }

  function setRange(low, high, save = true) {
    if (!(Number.isFinite(low) && Number.isFinite(high) && low < high)) return refresh();
    tone.range = [low, high];
    const opened = item.ranges.opened;
    if (low === opened[0] && high === opened[1]) delete tone.range;
    update(save);
  }

  function setThreshold(changes, save = true) {
    tone.threshold = {on: false, value: 0, fade: true, ...tone.threshold, ...changes};
    update(save);
  }

  const step = () => (span[1] - span[0]) / 1000;
  lowHandle.addEventListener("input", () => {
    const high = range()[1];
    setRange(Math.min(fromHandle(lowHandle), high - step()), high, false);
  });
  highHandle.addEventListener("input", () => {
    const low = range()[0];
    setRange(low, Math.max(fromHandle(highHandle), low + step()), false);
  });
  for (const handle of [lowHandle, highHandle, cutHandle]) {
    handle.addEventListener("pointerdown", event => changed({drag: event}));
    handle.addEventListener("change", () => changed({save: true}));
  }
  lowField.addEventListener("change", () => setRange(lowField.valueAsNumber, range()[1]));
  highField.addEventListener("change", () => setRange(range()[0], highField.valueAsNumber));
  auto.addEventListener("click", () => setRange(...measuredRange(item)));
  full.addEventListener("click", () => setRange(...span));
  reset.addEventListener("click", () => {
    delete tone.range;
    update();
  });
  locked?.addEventListener("click", () => {
    lock.set(lock.get() ? null : [...range()]);
    refresh();
    changed({save: true});
  });
  cutOn.addEventListener("change", () => setThreshold({on: cutOn.checked}));
  cutHandle.addEventListener("input", () => setThreshold({value: cutHandle.valueAsNumber}, false));
  cutField.addEventListener("change", () => {
    if (Number.isFinite(cutField.valueAsNumber) && cutField.valueAsNumber >= 0) setThreshold({value: cutField.valueAsNumber});
    else refresh();
  });
  fade.addEventListener("click", () => setThreshold({fade: true}));
  hide.addEventListener("click", () => setThreshold({fade: false}));
  negativeOn.addEventListener("change", () => {
    tone.negative = negativeOn.checked;
    update();
  });

  return {
    node,
    get look() { return look; },
    show(shown, settings, title) {
      // Bind to a layer on display and paint it with its settings. Returns false if it has no contrast to set.
      item = shown;
      tone = settings;
      name = title;
      const usable = toneAdjustable(item);
      node.hidden = !usable;
      if (!usable) {
        look = null;
        if (item.volume.colormap !== item.gradient) setGradient(item.volume, item.gradient);
        return false;
      }
      span = fullRange(item);
      const map = item.kind === "map";
      cut.hidden = !map;
      if (locked) locked.hidden = !map;
      // A locked range goes to whichever map is shown next.
      if (map && lock?.get()) tone.range = [...lock.get()];
      const series = item.sequence ? " in the frame on display" : "";
      auto.title = item.volume.rangeSharedBy ? "The range that every frame shares (viewer-derived)"
        : (map ? "From the lowest value to the 98th percentile" : "The 2nd to 98th percentile")
          + " of the values" + series + " (viewer-derived)";
      full.title = "From the lowest to the highest value" + series;
      for (const [control, label] of [[lowHandle, "low"], [highHandle, "high"], [lowField, "low"], [highField, "high"]]) {
        control.setAttribute("aria-label", name + " contrast " + label);
      }
      // The threshold counts from zero, up to the value that lies furthest from it.
      const size = Math.max(Math.abs(span[0]), Math.abs(span[1]));
      cutHandle.max = String(size);
      cutHandle.step = String(10 ** Math.floor(Math.log10(size / 200)));
      cutHandle.setAttribute("aria-label", name + " threshold");
      cutField.setAttribute("aria-label", name + " threshold value");
      const colorsOfNegatives = nv.colormap(negativeGradient(item.gradient));
      const context = negativePreview.getContext("2d");
      for (let x = 0; x < negativePreview.width; x++) {
        context.fillStyle = "rgb(" + rampColor(colorsOfNegatives, x / (negativePreview.width - 1)).join(",") + ")";
        context.fillRect(x, 0, 1, negativePreview.height);
      }
      look = applyTone(nv, item, tone);
      refresh();
      return true;
    },
    hide() {
      item = look = null;
      node.hidden = true;
    },
    // The volume that the controls are bound to, if they are in use.
    get volume() { return item?.volume; },
    // The mouse set the contrast of the volume itself.
    adopt(low, high) {
      if (!item) return;
      tone.range = [low, high];
      if (low === item.volume.robust_min && high === item.volume.robust_max) delete tone.range;
      update();
    },
  };
}

function createColorBar(nv) {
  // A strip beside the image that says which color means which value, for one layer at a time.
  const get = id => document.getElementById(id);
  const host = document.querySelector(".results-canvas");
  const bar = get("color-bar"), toggle = get("results-colorbar");
  const title = get("color-bar-name"), scale = get("color-bar-scale"), ramp = get("color-bar-ramp");
  const ticks = get("color-bar-ticks"), marker = get("color-bar-value");
  let shown = null, value = null;

  function limits() {
    const {low, high, negative} = shown.look;
    return negative ? [-high, high] : [low, high];
  }

  function place(element, amount) {
    const [from, to] = limits();
    element.style.top = 100 * (1 - Math.min(1, Math.max(0, (amount - from) / (to - from)))) + "%";
  }

  function mark() {
    const visible = Boolean(shown) && Number.isFinite(value);
    marker.hidden = !visible;
    if (visible) {
      place(marker, value);
      const [from, to] = limits();
      marker.textContent = formatScaleMark(value, to - from);
    }
    // A tick label under the marker would be unreadable.
    const height = scale.clientHeight || 1;
    for (const tick of ticks.children) {
      const apart = Math.abs(parseFloat(tick.style.top) - parseFloat(marker.style.top)) / 100 * height;
      tick.classList.toggle("is-covered", visible && apart < 14);
    }
  }

  function draw() {
    const active = toggle.checked;
    host.classList.toggle("has-color-bar", active);
    bar.hidden = !active;
    ticks.replaceChildren();
    title.textContent = title.title = shown ? shown.name : "";
    ramp.hidden = !shown;
    if (!active || !shown) {
      marker.hidden = true;
      return;
    }
    const [from, to] = limits();
    paintTone(ramp, shown.look, from, to, true);
    // About five round steps.
    const rough = (to - from) / 5, power = 10 ** Math.floor(Math.log10(rough));
    const step = [1, 2, 2.5, 5, 10].map(factor => factor * power).find(size => size >= rough);
    for (let count = Math.ceil(from / step - 1e-9); count * step <= to + step * 1e-9; count++) {
      const amount = count * step;
      const tick = document.createElement("span");
      tick.textContent = formatScaleMark(amount, to - from);
      place(tick, amount);
      ticks.append(tick);
    }
    mark();
  }

  toggle.addEventListener("change", () => {
    sessionStorage.setItem("rvz-color-bar", String(toggle.checked));
    draw();
    nv.resizeListener();
  });
  const saved = sessionStorage.getItem("rvz-color-bar");
  if (saved !== null) toggle.checked = saved === "true";
  new ResizeObserver(() => { if (shown && toggle.checked) draw(); }).observe(scale);
  draw();

  return {
    // The layer to describe: {id, volume, name, look}, with the volume's own id, or null for none.
    show(entry) {
      if (entry?.id !== shown?.id) value = null;
      shown = entry?.look ? entry : null;
      draw();
    },
    locate(location) {
      const sample = shown && location.values.find(sample => sample.id === shown.id);
      value = sample && voxelInLayer(shown.volume, sample.vox) ? sample.value : null;
      mark();
    },
  };
}
