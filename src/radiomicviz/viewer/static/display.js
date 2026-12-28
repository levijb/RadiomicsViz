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

function toneReach(item, held = null) {
  // The values that a layer's contrast handles reach, or null if it has no contrast to set: one value, or none.
  // `held` is a range that a lock keeps for it.
  if (!item?.ranges) return null;
  let [low, high] = fullRange(item);
  if (!(Number.isFinite(low) && Number.isFinite(high))) return null;
  if (low === high) {
    // One value has no range of its own, but the layer may: the one that a lock holds for every map, or the
    // one that its sequence opened with. Another frame must not lose the settings, nor this one ignore them.
    const [from, to] = held || (item.sequence ? item.ranges.opened : [low, high]);
    if (Number.isFinite(from) && Number.isFinite(to)) [low, high] = [Math.min(low, from), Math.max(high, to)];
  }
  return low < high ? [low, high] : null;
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
      // A file that scales its values by a negative number has NiiVue's pairs the other way round.
      const [least, most] = [volume.global_min, volume.global_max].sort((a, b) => a - b);
      const [from, high] = [volume.robust_min, volume.robust_max].sort((a, b) => a - b);
      const low = item.kind === "map" ? Math.min(least, from) : from;
      ranges.measured = low < high ? [low, high] : fullRange(item);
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

function capFadeOpacity(nv) {
  // NiiVue fades a value below the threshold by (value / threshold)², but it multiplies the opacity of every value
  // above the threshold by that factor too, which is more than 1. Compile its three scalar shaders with the factor
  // capped, so that a faded map keeps the opacity it was given.
  const gl = nv.gl;
  const uncapped = "FragColor.a *= pow(f / cal_min, 2.0);";
  for (const name of ["orientShaderU", "orientShaderI", "orientShaderF"]) {
    const shader = nv[name];
    const [vertex, fragment] = [gl.VERTEX_SHADER, gl.FRAGMENT_SHADER].map(type => gl.getShaderSource(
      gl.getAttachedShaders(shader.program).find(part => gl.getShaderParameter(part, gl.SHADER_TYPE) === type)));
    if (!fragment.includes(uncapped)) {
      console.warn("NiiVue's fade has changed: check capFadeOpacity.");
      continue;
    }
    nv[name] = new shader.constructor(gl, vertex,
      fragment.replace(uncapped, "FragColor.a *= min(1.0, pow(f / cal_min, 2.0));"));
  }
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
    // Values below zero are colored by their distance from zero: on the same range, or on its mirror image
    // if the range itself lies below zero.
    mirror: high > 0 ? [low, high] : [-high, -low],
    colors: nv.colormap(item.gradient),
    negativeColors: negative ? nv.colormap(negativeGradient(item.gradient)) : null,
  };
}

function rampColor(colors, low, high, value) {
  // NiiVue keeps a gradient's first two colors for values that it does not paint.
  const at = Math.max(2, Math.round(255 * Math.min(1, Math.max(0, (value - low) / (high - low))))) * 4;
  return [colors[at], colors[at + 1], colors[at + 2], colors[at + 3]];
}

function toneColor(look, value) {
  // The color and opacity (0 to 1) that a value is painted with, or null if it is not painted.
  if (!Number.isFinite(value)) return null;
  const {low, high, threshold} = look;
  if (!threshold) {
    // A scan's values at or below the range get the gradient's very first color.
    if (!look.map && value <= low) return [look.colors[0], look.colors[1], look.colors[2], 1];
    return [...rampColor(look.colors, low, high, value).slice(0, 3), 1];
  }
  const size = Math.abs(value);
  if (value <= 0 && !(look.negative && value < 0)) return null;
  let opacity = 1;
  if (threshold.fade) {
    if (size < threshold.value) opacity = (size / threshold.value) ** 2;
  } else if (size <= threshold.value) return null;
  const color = value > 0 ? rampColor(look.colors, low, high, value)
    : rampColor(look.negativeColors, ...look.mirror, size);
  return [...color.slice(0, 3), opacity];
}

function toneTable(colors, from, to, low, high, shade = () => 1) {
  // A gradient for NiiVue whose 256 colors cover the values from..to, where the layer's own gradient covers
  // low..high. NiiVue keeps the first color for what it does not paint, and gives the last one to every value
  // from `to` on. `shade` darkens a value's color.
  const table = {R: [], G: [], B: [], A: [], I: []};
  for (let index = 0; index < 256; index++) {
    const value = index === 255 ? to : from + (index + 0.5) / 256 * (to - from);
    const [red, green, blue, alpha] = rampColor(colors, low, high, value);
    const dark = Math.min(1, Math.max(0, shade(value)));
    table.R.push(red * dark);
    table.G.push(green * dark);
    table.B.push(blue * dark);
    table.A.push(index ? Math.max(1, alpha) : 0);
    table.I.push(index);
  }
  return table;
}

function belowTable(colors, emptyEnd) {
  // A gradient of one color, for the values below a map's range. `emptyEnd` leaves its last color unpainted.
  const table = {R: [], G: [], B: [], A: [], I: []};
  for (let index = 0; index < 256; index++) {
    table.R.push(colors[8]);
    table.G.push(colors[9]);
    table.B.push(colors[10]);
    table.A.push(emptyEnd && index === 255 ? 0 : 255);
    table.I.push(index);
  }
  return table;
}

function applyTone(nv, item, tone) {
  // Set NiiVue's display fields for the layer. The caller redraws.
  //
  // NiiVue paints the values above cal_min with a gradient that ends at cal_max. It can paint the values below
  // a second limit with a second gradient, which it means for negative values. A map needs more: values below
  // its range keep the first color, and a threshold must not move the colors. So the viewer hands NiiVue
  // gradients of its own that it resamples for the layer.
  const volume = item.volume, look = toneLook(nv, item, tone);
  const {low, high, threshold} = look;
  let gradient = item.gradient, second = "", type = 0, start = low, end = high, below = null;
  if (look.map) {
    const own = "rvz-tone-" + item.id;
    const lowest = fullRange(item)[0];
    const cut = threshold?.value;
    const table = (from, shade) => {
      gradient = own;
      nv.addColormap(own, toneTable(look.colors, from, end, low, high, shade));
    };
    const firstColorBelow = emptyEnd => {
      second = own + "-below";
      nv.addColormap(second, belowTable(look.colors, emptyEnd));
    };
    if (!threshold) {
      // Every finite value is painted. Those below the range get its first color, through the second gradient.
      start = justBelow(low);
      if (low > lowest) {
        firstColorBelow(false);
        // The gradient has one color, so its width does not matter, but NiiVue keeps its ends in single
        // precision: around a large value, a gap of 1 would be none.
        below = [Math.fround(start - Math.max(1, Math.abs(start))), start];
      }
    } else if (!threshold.fade && !look.negative && cut < low) {
      // The range keeps the whole gradient. The second one paints the values between the threshold and the
      // range in the first color. Its last color is empty, and it is placed so that the threshold is the
      // highest value to get it.
      start = justBelow(low);
      firstColorBelow(true);
      below = [(512 * cut - start) / 511, start];
    } else {
      // The gradient starts at the threshold, or at zero for a fade. An overlay fades through its opacity,
      // which NiiVue does between zero and cal_min when asked. The first layer has nothing behind it but
      // black, and NiiVue ignores its opacity, so its colors darken instead.
      const fading = threshold.fade && cut > 0;
      const shade = fading && !item.overlay ? value => (value / cut) ** 2 : undefined;
      type = fading && item.overlay ? 1 : 0;
      start = fading && !item.overlay ? 0 : cut;
      end = Math.max(high, justAbove(cut));
      table(fading ? 0 : cut, shade);
      if (look.negative) {
        const far = Math.max(look.mirror[1], justAbove(cut));
        second = own + "-negative";
        nv.addColormap(second, toneTable(look.negativeColors, fading ? 0 : cut, far, ...look.mirror, shade));
        below = [-far, -start];
      }
    }
  }
  if (volume.colormap !== gradient) setGradient(volume, gradient);
  volume.colormapNegative = second;
  volume.colormapType = type;
  volume.cal_min = start;
  volume.cal_max = end;
  [volume.cal_minNeg, volume.cal_maxNeg] = below || [NaN, NaN];
  // The page keeps this layer's contrast from frame to frame.
  item.toned = true;
  return look;
}

function formatTone(value, span) {
  // Round to a fraction of the range on display.
  if (!Number.isFinite(value)) return "";
  const decimals = span > 0 ? Math.min(12, Math.max(0, 3 - Math.floor(Math.log10(span)))) : 6;
  return String(Number(value.toFixed(decimals)));
}

function formatSetting(value) {
  // A number that the user can set: all the digits that single-precision data can tell apart.
  return Number.isFinite(value) ? String(Number(value.toPrecision(7))) : "";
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
  // The track is painted at its own width, which it only has once its panel is on the page.
  new ResizeObserver(() => {
    if (look) paintTone(colors, look, span[0], span[1], false);
  }).observe(colors);
  const fromHandle = handle => {
    // The ends are the layer's lowest and highest value. In between, one digit more than the handle's step.
    const at = handle.valueAsNumber, step = (span[1] - span[0]) / 1000;
    if (at <= 0 || at >= 1000) return span[at <= 0 ? 0 : 1];
    return Number((span[0] + at * step).toFixed(Math.min(12, Math.max(0, 1 - Math.floor(Math.log10(step))))));
  };
  const toHandle = value => String(Math.round(1000 * Math.min(1, Math.max(0, (value - span[0]) / (span[1] - span[0])))));
  const same = (a, b) => Math.abs(a[0] - b[0]) + Math.abs(a[1] - b[1]) <= 1e-9 * (span[1] - span[0]);
  const range = () => tone.range || item.ranges.opened;

  function refresh() {
    // Show the tone. Nothing here changes it.
    const [low, high] = range();
    lowHandle.value = toHandle(low);
    highHandle.value = toHandle(high);
    // The upper handle lies on top. In the right half the lower one does, so that two handles
    // at one end can always be pulled apart.
    lowHandle.classList.toggle("is-above", lowHandle.valueAsNumber > 500);
    lowField.value = formatSetting(low);
    highField.value = formatSetting(high);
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
    cutField.value = formatSetting(threshold.value || 0);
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
      const map = item.kind === "map";
      const reach = toneReach(item, map ? lock?.get() : null);
      node.hidden = !reach;
      if (!reach) {
        look = null;
        if (item.volume.colormap !== item.gradient) setGradient(item.volume, item.gradient);
        return false;
      }
      span = reach;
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
        const [red, green, blue] = rampColor(colorsOfNegatives, 0, negativePreview.width - 1, x);
        context.fillStyle = "rgb(" + [red, green, blue].join(",") + ")";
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
    // The mouse set the contrast of the volume itself. A box over an infinite value gives no range to keep.
    adopt(low, high) {
      if (!item) return;
      if (low === item.volume.robust_min && high === item.volume.robust_max) delete tone.range;
      // NiiVue gives the pair the other way round for a file that scales its values by a negative number.
      else if (Number.isFinite(low) && Number.isFinite(high) && low !== high) tone.range = [Math.min(low, high), Math.max(low, high)];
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
    const {low, high, negative, mirror} = shown.look;
    return negative ? [-mirror[1], Math.max(high, mirror[1])] : [low, high];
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

  function steps() {
    // About five round values between the ends of the bar.
    const [from, to] = limits();
    const rough = (to - from) / 5, power = 10 ** Math.floor(Math.log10(rough));
    const step = [1, 2, 2.5, 5, 10].map(factor => factor * power).find(size => size >= rough);
    const amounts = [];
    for (let count = Math.ceil(from / step - 1e-9); count * step <= to + step * 1e-9; count++) amounts.push(count * step);
    return amounts;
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
    for (const amount of steps()) {
      const tick = document.createElement("span");
      tick.textContent = formatScaleMark(amount, to - from);
      place(tick, amount);
      ticks.append(tick);
    }
    mark();
  }

  function paint(context, left, top, width, height, scale, withValue) {
    // The same strip in a saved picture, `scale` times as large as on the page. It lays out as results.css does.
    const [from, to] = limits();
    const px = amount => amount * scale;
    context.save();
    context.translate(left, top);
    context.fillStyle = "#0b0e19";
    context.fillRect(0, 0, width, height);
    context.fillStyle = "#293653";
    context.fillRect(0, 0, Math.max(1, Math.round(scale)), height);
    // The name, broken wherever the strip ends, on four lines at most.
    context.font = px(11) + "px system-ui, sans-serif";
    context.textAlign = "center";
    context.textBaseline = "top";
    context.fillStyle = "#a0acc5";
    const lines = [""];
    for (const letter of shown.name) {
      if (context.measureText(lines.at(-1) + letter).width > width - px(12)) lines.push("");
      lines[lines.length - 1] += letter;
    }
    lines.slice(0, 4).forEach((line, index) => context.fillText(line, width / 2, px(10 + index * 14.3)));
    // Whole pixels, so that the rows of the ramp do not blend with what lies under them.
    const start = Math.round(px(10 + Math.min(4, lines.length) * 14.3 + 12)), tall = Math.round(height - px(22)) - start;
    const y = amount => start + (1 - Math.min(1, Math.max(0, (amount - from) / (to - from)))) * tall;
    // Checks show through where a value is not painted.
    for (let row = 0; row * px(8) < tall; row++) {
      for (const column of [0, 1]) {
        context.fillStyle = (row + column) % 2 ? "#0b0e19" : "#232b42";
        context.fillRect(px(18 + column * 8), start + row * px(8), px(8), Math.min(px(8), tall - row * px(8)));
      }
    }
    for (let row = 0; row < tall; row++) {
      const color = toneColor(shown.look, to - (row + 0.5) / tall * (to - from));
      if (!color) continue;
      context.fillStyle = "rgba(" + color.join(",") + ")";
      context.fillRect(px(18), start + row, px(16), 1);
    }
    context.strokeStyle = "#56617c";
    context.lineWidth = Math.max(1, scale);
    context.strokeRect(px(18), start, px(16), tall);
    context.font = px(11) + "px Consolas, ui-monospace, monospace";
    context.textAlign = "left";
    context.textBaseline = "middle";
    const marked = withValue && Number.isFinite(value);
    for (const amount of steps()) {
      if (marked && Math.abs(y(amount) - y(value)) < px(14)) continue;
      context.fillStyle = "#8792ad";
      context.fillRect(px(38), y(amount), px(4), Math.max(1, scale));
      context.fillStyle = "#dde1e7";
      context.fillText(formatScaleMark(amount, to - from), px(45), y(amount));
    }
    if (marked) {
      // The value at the crosshair, as the page marks it.
      const text = formatScaleMark(value, to - from);
      context.font = "700 " + px(11) + "px Consolas, ui-monospace, monospace";
      context.fillStyle = "#ffd34d";
      context.beginPath();
      context.moveTo(px(6), y(value) - px(6));
      context.lineTo(px(16), y(value));
      context.lineTo(px(6), y(value) + px(6));
      context.fill();
      context.fillRect(px(38), y(value) - px(8), context.measureText(text).width + px(8), px(16));
      context.fillStyle = "#111";
      context.fillText(text, px(42), y(value));
    }
    context.restore();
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
    // Whether there is a layer to describe, and whether the page shows the bar for it.
    get available() { return Boolean(shown); },
    get on() { return Boolean(shown) && toggle.checked; },
    paint,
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
