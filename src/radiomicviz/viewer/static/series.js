"use strict";

// What the workspaces do with a 4D image: play its frames, and draw the values of one voxel through all of them.

function createFramePlayer(nav) {
  const get = id => document.getElementById(id);
  const slider = get("frame-index"), button = get("frame-play"), speed = get("frame-speed"), position = get("frame-position");
  // The frame that was asked for last, when the next one is due, and whether this is what moves the slider.
  let expected = null, due = 0, timer, stepping = false;
  const speedKey = "rvz-frame-speed", saved = sessionStorage.getItem(speedKey);
  if (Array.from(speed.options).some(option => option.value === saved)) speed.value = saved;

  function show(playing) {
    nav.playing = playing;
    clearTimeout(timer);
    button.textContent = playing ? "❚❚" : "▶";
    button.setAttribute("aria-label", playing ? "Pause" : "Play");
    button.title = (playing ? "Pause" : "Play the frames") + " (P)";
    // A screen reader would have to read out every frame.
    position.setAttribute("aria-live", playing ? "off" : "polite");
  }

  function step() {
    // A tab that nobody sees waits where it is.
    if (document.hidden) return;
    due = performance.now() + 1000 / Number(speed.value);
    expected = (Number(slider.value) + 1) % (Number(slider.max) + 1);
    slider.value = String(expected);
    stepping = true;
    slider.dispatchEvent(new Event("input", {bubbles: true}));
    stepping = false;
  }

  function wait() {
    clearTimeout(timer);
    timer = setTimeout(step, Math.max(0, due - performance.now()));
  }

  button.addEventListener("click", () => {
    if (nav.playing) return show(false);
    show(true);
    expected = null;
    step();
  });
  speed.addEventListener("change", () => sessionStorage.setItem(speedKey, speed.value));
  // Whoever moves to a frame wants to look at it.
  slider.addEventListener("input", () => { if (!stepping) show(false); });
  document.addEventListener("visibilitychange", () => { if (nav.playing && !document.hidden) wait(); });
  document.addEventListener("viewer-study-stale", () => show(false));
  show(false);
  return {
    changed(state, frame) {
      if (state === "chosen") button.disabled = Number(slider.max) < 1;
      if (!nav.playing) return;
      // Another frame than the one that was asked for is on display when that one could not be shown.
      if (state === "shown" && (expected === null || frame === expected)) wait();
      else show(false);
    },
  };
}

function createFrameCurves(nv, nav) {
  const get = id => document.getElementById(id);
  const slider = get("frame-index"), section = get("frame-curves"), list = get("frame-curve-list");
  // Long enough to read nothing while the crosshair is being dragged.
  const RESTS_MS = 120;
  // A drive that failed may answer again. Until then, a sequence that plays does not ask for every frame.
  const RETRY_MS = 5000;
  const HEIGHT = 92, TOP = 7, BOTTOM = 16, RIGHT = 6;
  const plots = new Map();
  let driver, shown = 0;
  const openKey = "rvz-frame-curves";
  section.open = sessionStorage.getItem(openKey) !== "closed";

  const svgNode = (name, attributes = {}) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", name);
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
    return node;
  };
  // Short enough for an axis. The line above the curve has the number itself.
  const short = value => {
    const size = Math.abs(value);
    return size && (size >= 1e6 || size < 1e-3) ? value.toExponential(2) : String(Number(value.toPrecision(size >= 1e4 ? 6 : 4)));
  };

  function createPlot() {
    const next = latestRequest();
    const node = document.createElement("div"), heading = document.createElement("div");
    const name = document.createElement("span"), reading = document.createElement("output");
    const svg = svgNode("svg", {role: "img"}), note = document.createElement("p");
    const path = svgNode("path", {class: "curve-line"});
    const now = svgNode("line", {class: "curve-now"}), dot = svgNode("circle", {class: "curve-dot", r: 3.5});
    const pointer = svgNode("line", {class: "curve-pointer"});
    const [high, low, first, last] = ["end", "end", "start", "end"].map(anchor => svgNode("text", {"text-anchor": anchor}));
    const base = svgNode("line", {class: "curve-axis"});
    node.className = "frame-curve";
    heading.className = "frame-heading";
    note.setAttribute("role", "status");
    svg.append(base, path, pointer, now, dot, high, low, first, last);
    heading.append(name, reading);
    node.append(heading, svg, note);
    let item, key = "", values = null, timer, cancel = new AbortController(), hover = null, left = 0, width = 0;
    let retryAt = Infinity;

    // The value for a frame of the slider. A declared order can leave it without one.
    const at = frame => {
      const own = item.mapping ? item.mapping[frame] : frame;
      return own === null ? null : values?.[own] ?? null;
    };
    const count = () => driver?.frames || 1;
    const x = frame => left + (count() > 1 ? frame / (count() - 1) : .5) * (width - left - RIGHT);

    function mark() {
      // The frame on display, and the one under the pointer.
      const frame = hover ?? shown, value = values && at(frame);
      const time = frameTime(driver, frame);
      reading.value = !values ? "" : (hover === null ? "" : (time || "Frame " + (frame + 1)) + ": ")
        + (value === null ? "No value" : formatValue(value, item.volume));
      const visible = Boolean(values) && width > 0;
      for (const [line, place] of [[now, shown], [pointer, hover]]) {
        line.toggleAttribute("hidden", !visible || place === null);
        if (!visible || place === null) continue;
        for (const [name, value] of [["x1", x(place)], ["x2", x(place)], ["y1", TOP - 4], ["y2", HEIGHT - BOTTOM]]) {
          line.setAttribute(name, value);
        }
      }
      const y = visible && value !== null && scale ? scale(value) : null;
      dot.toggleAttribute("hidden", y === null);
      if (y === null) return;
      dot.setAttribute("cx", x(frame));
      dot.setAttribute("cy", y);
    }

    let scale = null;
    function draw() {
      svg.toggleAttribute("hidden", !values);
      width = svg.clientWidth;
      if (!values || !width) return mark();
      // A damaged header can declare any number of frames, but no more than these have values.
      const length = Math.min(count(), item.mapping ? item.mapping.length : values.length);
      const own = Array.from({length}, (_, frame) => at(frame)), known = own.filter(value => value !== null);
      const lowest = known.reduce((a, b) => Math.min(a, b), Infinity), highest = known.reduce((a, b) => Math.max(a, b), -Infinity);
      const flat = !(highest > lowest);
      high.textContent = known.length && !flat ? short(highest) : "";
      low.textContent = known.length ? short(lowest) : "";
      left = Math.max(high.textContent.length, low.textContent.length) * 6 + 8;
      const bottom = HEIGHT - BOTTOM - 3;
      scale = value => flat ? (TOP + bottom) / 2 : bottom - (value - lowest) / (highest - lowest) * (bottom - TOP);
      let line = "";
      own.forEach((value, frame) => {
        if (value === null) return;
        const place = x(frame).toFixed(2) + " " + scale(value).toFixed(2);
        // A value between two that are missing is a dot.
        line += (frame && own[frame - 1] !== null ? "L" : "M") + place + (own[frame + 1] == null ? "h0" : "");
      });
      path.setAttribute("d", line);
      for (const [text, place, height] of [[high, left - 5, TOP + 4], [low, left - 5, flat ? scale(lowest) + 4 : bottom + 3],
        [first, left, HEIGHT - 3], [last, width - RIGHT, HEIGHT - 3]]) {
        text.setAttribute("x", place);
        text.setAttribute("y", height);
      }
      first.textContent = frameTime(driver, 0) || "1";
      last.textContent = count() > 1 ? frameTime(driver, count() - 1) || String(count()) : "";
      for (const [name, value] of [["x1", left], ["x2", width - RIGHT], ["y1", HEIGHT - BOTTOM], ["y2", HEIGHT - BOTTOM]]) {
        base.setAttribute(name, value);
      }
      svg.setAttribute("aria-label", "Stored values of " + item.name + " at the crosshair in " + count() + " frames"
        + (known.length ? ", from " + short(lowest) + " to " + short(highest) : ""));
      mark();
    }

    function show(found, text) {
      values = found;
      node.classList.remove("is-waiting");
      note.textContent = text;
      draw();
    }

    async function read(world) {
      const current = next();
      cancel.abort();
      cancel = new AbortController();
      try {
        const response = await viewerFetch(item.url + "&at=" + world.join(","), {signal: cancel.signal});
        const answer = await response.json();
        if (!current()) return;
        if (!response.ok) throw new Error(answer.message);
        show(answer.values, !answer.values.some(value => value !== null) ? "No values at the crosshair."
          : answer.values.length < item.frames ? "Only the first " + answer.values.length + " of " + item.frames + " frames could be read." : "");
      } catch (error) {
        if (!current() || error.name === "AbortError") return;
        retryAt = performance.now() + RETRY_MS;
        show(null, error.message);
      }
    }

    function forget() {
      next();
      cancel.abort();
      clearTimeout(timer);
      key = "";
      retryAt = Infinity;
    }

    const under = event => {
      const share = (event.clientX - svg.getBoundingClientRect().left - left) / (width - left - RIGHT);
      return Math.min(count() - 1, Math.max(0, Math.round(share * (count() - 1))));
    };
    svg.addEventListener("pointermove", event => {
      if (!values) return;
      hover = under(event);
      mark();
    });
    svg.addEventListener("pointerleave", () => {
      hover = null;
      mark();
    });
    svg.addEventListener("click", event => {
      // A finger has already left by now.
      if (!values || slider.disabled) return;
      slider.value = String(under(event));
      slider.dispatchEvent(new Event("input", {bubbles: true}));
    });
    new ResizeObserver(() => { if (svg.clientWidth !== width) draw(); }).observe(node);
    return {
      node, mark, forget,
      volume: () => item.volume,
      set(layer) {
        const other = item?.url !== layer.url;
        item = layer;
        name.textContent = name.title = layer.name;
        if (!other) return draw();
        forget();
        show(null, "");
      },
      locate() {
        // The center of the voxel whose value the page shows under the image (createWorkspaceReadout).
        const {volume} = item, voxel = Array.from(volume.mm2vox(nv.frac2mm(nv.scene.crosshairPos, 0, true))).slice(0, 3);
        const inside = voxelInLayer(volume, voxel), m = volume.matRAS;
        const world = [0, 4, 8].map(row => m[row] * voxel[0] + m[row + 1] * voxel[1] + m[row + 2] * voxel[2] + m[row + 3]);
        const place = inside ? world.join(",") : "outside";
        if (place === key && performance.now() < retryAt) return;
        forget();
        key = place;
        if (!inside) return show(null, "The crosshair is outside this image.");
        node.classList.add("is-waiting");
        if (!values) note.textContent = "Reading…";
        timer = setTimeout(() => read(world), RESTS_MS);
      },
    };
  }

  function locate() {
    if (section.open && nv.volumes.length) for (const plot of plots.values()) plot.locate();
  }

  section.addEventListener("toggle", () => {
    sessionStorage.setItem(openKey, section.open ? "open" : "closed");
    if (section.open) return locate();
    // Nothing is read for a curve that nobody sees.
    forget();
  });
  // Every curve is read again, at the next place that is on display.
  const forget = () => { for (const plot of plots.values()) plot.forget(); };
  document.addEventListener("viewer-study-stale", forget);
  return {
    locate, forget,
    changed(state, frame) {
      if (state !== "shown") return;
      shown = frame;
      for (const plot of plots.values()) plot.mark();
    },
    show(sequence, chosen) {
      // One curve for each image or map with frames that is on display, in the order of the slider's frames. A frame
      // without an overlay keeps the overlay's curve, with the grid of the frame before.
      driver = sequence;
      const layers = chosen.map(layer => ({...layer, volume: layer.volume || plots.get(layer.id)?.volume()}))
        .filter(layer => layer.volume);
      const ids = new Set(layers.map(layer => layer.id));
      for (const [id, plot] of plots) {
        if (ids.has(id)) continue;
        plot.forget();
        plot.node.remove();
        plots.delete(id);
      }
      for (const layer of layers) {
        if (!plots.has(layer.id)) {
          const plot = createPlot();
          plots.set(layer.id, plot);
          list.append(plot.node);
        }
        plots.get(layer.id).set(layer);
      }
      section.hidden = !layers.length;
      locate();
    },
  };
}

function createSeriesControls(nv, nav) {
  const player = createFramePlayer(nav), curves = createFrameCurves(nv, nav);
  nav.watch((...change) => {
    player.changed(...change);
    curves.changed(...change);
  });
  return curves;
}
