"use strict";

(async () => {
  const get = id => document.getElementById(id);
  const message = get("manual-message");
  const background = get("manual-background"), map = get("manual-map"), masks = get("manual-masks");
  const maskOptions = get("manual-mask-options"), panels = get("manual-layers"), readout = get("readout");
  const inputs = ["r", "a", "s"].map(axis => get("world-" + axis));
  const names = new Map();
  const nv = new niivue.Niivue({
    isNearestInterpolation: true, isForceMouseClickToVoxelCenters: true, isSliceMM: true,
    isColorbar: false, backColor: [0, 0, 0, 1], crosshairWidth: 0.5, crosshairWidthUnit: "percent",
  });
  const renderer = createFrameRenderer(nv, names, readout);
  const nav = createFrameNavigation(nv, () => update({refresh: true}), true);
  let workspace, storage, prefs, selection, solo = null;
  let state, visible = new Map(), initialWorld;

  async function request(url, options) {
    const response = await viewerFetch(url, options);
    if (!response.ok) throw new Error((await response.json()).message);
    return response;
  }

  function save() {
    sessionStorage.setItem(storage, JSON.stringify(prefs));
  }

  function describe(layer) {
    if (!layer.affine) return layer.title;
    const [r, a, s] = layer.affine;
    const fmt = value => Number(value.toFixed(4));
    const spacing = r.slice(0, 3).map((_, i) => fmt(Math.hypot(r[i], a[i], s[i])));
    const direction = layer.affine.map(row => row.slice(0, 3).map((n, i) => fmt(n / spacing[i])).join(" "));
    return layer.title + " · " + layer.size.join(" × ") + " · " + layer.units
      + "\nOrigin RAS " + [r[3], a[3], s[3]].map(fmt).join(", ")
      + "\nSpacing " + spacing.join(", ") + "\nOrientation\n" + direction.join("\n");
  }

  function pairing(layer) {
    if (layer.error) return "Overlay unavailable — " + layer.error;
    if (layer.confirmed) return "";
    const {differences, corner_delta_mm} = layer.comparison;
    const verify = "Confirm these files belong to the same subject, visit and aligned space.";
    if (!differences.length) return "Grids match. " + verify;
    return "Overlapping grids differ in " + differences.join(", ") + " (maximum corner difference "
      + corner_delta_mm + " mm). " + verify;
  }

  function styleFor(id) {
    return selection.styles[id] ??= {color: "", opacity: 0.65, visible: true};
  }

  function listing() {
    const files = state.files;
    background.replaceChildren(new Option("None", ""), ...files.filter(file => file.kind === "image")
      .map(file => new Option(file.title, file.id)));
    background.value = state.background || "";
    background.disabled = !state.background;
    get("image-name").textContent = files.find(file => file.id === state.background)?.title || "";
    map.replaceChildren(new Option("None", ""), ...files.filter(file => file.kind === "map")
      .map(file => new Option(file.title, file.id)));
    map.value = selection.map;
    map.disabled = !state.background;
    const summary = masks.querySelector("summary");
    summary.setAttribute("aria-disabled", String(!state.background));
    get("manual-mask-count").textContent = selection.masks.length ? selection.masks.length + " selected" : "None";
    maskOptions.replaceChildren();
    for (const file of files.filter(file => file.kind === "labels")) {
      const label = document.createElement("label");
      const input = document.createElement("input");
      label.className = "results-check";
      input.type = "checkbox";
      input.checked = selection.masks.includes(file.id);
      input.addEventListener("change", () => {
        selection.masks = input.checked ? [...selection.masks, file.id] : selection.masks.filter(id => id !== file.id);
        if (solo === file.id && !input.checked) solo = null;
        get("manual-mask-count").textContent = selection.masks.length ? selection.masks.length + " selected" : "None";
        save();
        update({refresh: true});
      });
      label.append(input, document.createTextNode(file.title));
      maskOptions.append(label);
    }
    for (const control of document.querySelectorAll("[data-overlay], [data-ready]")) control.disabled = !state.background;
  }

  function chooseURL(layer, frame = 0, independent = false) {
    const revision = independent ? layer.standalone_revision : layer.revision;
    return "/api/files/" + layer.id + "?revision=" + revision + "&frame=" + frame
      + (independent ? "&independent=1" : "");
  }

  async function approve(layer, order) {
    try {
      await request(chooseURL(layer) + (order ? "&same_order=1" : ""), {method: "POST"});
    } catch (error) {
      message.textContent = error.message;
    }
    await update({refresh: true});
  }

  function makeButton(name, action, attribute) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = name;
    button.addEventListener("click", action);
    if (attribute) button.setAttribute(attribute, "");
    return button;
  }

  function renderPanel(base, layer, item, allowsPair, issue) {
    const panel = document.createElement("fieldset");
    panel.dataset.layer = layer.id;
    const title = document.createElement("legend");
    title.textContent = layer.title;
    panel.append(title);
    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.textContent = "Spatial geometry";
    const geometry = document.createElement("pre");
    geometry.textContent = describe(base) + "\n\n" + describe(layer);
    details.append(summary, geometry);
    panel.append(details);
    const relationship = document.createElement("p");
    relationship.className = "manual-relationship";
    if (issue) relationship.textContent = issue;
    else if (solo === layer.id) relationship.textContent = "Inspecting independently";
    else if (!layer.confirmed || layer.error) relationship.textContent = pairing(layer);
    else if (layer.sequence && !layer.same_order) {
      relationship.textContent = layer.can_pair ? "Confirm same-order frame correspondence before displaying."
        : "No matching frame correspondence. Inspect this sequence independently.";
    } else relationship.textContent = "Showing " + layer.title;
    panel.append(relationship);
    if (allowsPair && !layer.error && !layer.confirmed) {
      panel.append(makeButton("Confirm aligned space", () => approve(layer, false), "data-confirm-space"));
    } else if (allowsPair && !layer.error && layer.sequence && layer.can_pair && !layer.same_order) {
      panel.append(makeButton("Confirm same-order frames", () => approve(layer, true), "data-confirm-order"));
    }
    if (layer.sequence) {
      const button = makeButton(solo === layer.id ? "Return to background" : "Inspect independently", () => {
        solo = solo === layer.id ? null : layer.id;
        update({refresh: true});
      });
      panel.append(button);
    }
    if (!item) return panel;
    const style = styleFor(layer.id);
    const controls = document.createElement("div");
    controls.className = "manual-style";
    const visibility = document.createElement("label");
    visibility.className = "results-check";
    const check = document.createElement("input");
    check.type = "checkbox";
    check.checked = style.visible;
    visibility.append(check, document.createTextNode("Show layer"));
    const opacity = document.createElement("label");
    const range = document.createElement("input");
    Object.assign(range, {type: "range", min: "0", max: "1", step: "0.05", value: String(style.opacity)});
    range.setAttribute("aria-label", layer.title + " opacity");
    const amount = document.createElement("output");
    const opacityRow = document.createElement("span");
    opacityRow.className = "results-range";
    opacityRow.append(range, amount);
    opacity.append(document.createTextNode("Opacity"), opacityRow);
    const color = document.createElement("div"), legend = document.createElement("div");
    legend.className = "label-legend";
    const ordinal = state.files.filter(file => file.kind === "labels").findIndex(file => file.id === layer.id);
    const config = colorChoices(nv, item, Math.max(0, ordinal));
    const selected = config.choices.some(choice => choice.id === style.color) ? style.color : config.fallback;
    function apply(value) {
      const rgb = applyColor(item, config, value);
      if (rgb) labelLegend(legend, item, rgb);
    }
    colorMenu(color, layer.title, config, selected, value => {
      style.color = value;
      apply(value);
      save();
      nv.updateGLVolume();
    });
    function applyOpacity() {
      item.volume.opacity = style.visible ? style.opacity : 0;
      amount.value = style.opacity.toFixed(2);
    }
    function updateOpacity() {
      applyOpacity();
      save();
      nv.updateGLVolume();
      nv.createOnLocationChange();
    }
    check.addEventListener("change", () => { style.visible = check.checked; updateOpacity(); });
    range.addEventListener("input", () => { style.opacity = range.valueAsNumber; updateOpacity(); });
    apply(selected);
    applyOpacity();
    controls.append(visibility, opacity, color, legend);
    panel.append(controls);
    return panel;
  }

  async function update({refresh = false, added = null} = {}) {
    const render = renderer.next();
    readout.textContent = "";
    let frame = 0;
    try {
      if (!state || refresh) {
        const files = await (await request("/api/files")).json();
        if (!render.current()) return;
        state = files;
        if (added) {
          if (added.kind === "map") selection.map = added.added[0];
          else selection.masks = [...new Set([...selection.masks, ...added.added])];
          save();
        }
        if (added) listing();
      }
      const base = state.files.find(file => file.id === state.background);
      if (!base) {
        nav.choose(null);
        return;
      }
      const selected = [selection.map, ...selection.masks]
        .map(id => state.files.find(file => file.id === id)).filter(Boolean);
      const independent = selected.find(layer => layer.id === solo);
      const driver = independent || base;
      frame = nav.choose(driver);
      nav.pending();
      const drawn = [await render.load(driver, chooseURL(driver, frame, Boolean(independent)), false)];
      if (!render.current()) return;
      const next = new Map();
      const nodes = [];
      for (const layer of selected) {
        let item, issue;
        const paired = !independent && !layer.error && layer.confirmed && (!layer.sequence || layer.same_order);
        if (paired || layer === independent) {
          try {
            item = layer === independent ? drawn[0]
              : await render.load(layer, chooseURL(layer, layer.sequence ? frame : 0), true);
          } catch (error) {
            issue = error.message;
          }
          if (!render.current()) return;
          if (item && paired) drawn.push(item);
          if (item) next.set(item.volume.id, styleFor(layer.id));
        }
        nodes.push(renderPanel(base, layer, item, !independent, issue));
      }
      if (!render.current()) return;
      const world = initialWorld;
      initialWorld = null;
      visible = next;
      panels.replaceChildren(...nodes);
      if (render.commit(drawn)) {
        if (world) {
          const fraction = nv.mm2frac(world, 0, true);
          if (insideVolume(fraction)) {
            nv.scene.crosshairPos = fraction;
            nv.drawScene();
            nv.createOnLocationChange();
          }
        }
        nav.display(frame);
      }
    } catch (error) {
      if (!render.current()) return;
      message.textContent = error.message;
      nav.failed();
    }
  }

  try {
    const initial = await (await request("/api/files")).json();
    workspace = initial.workspace;
    storage = "rvz-manual-" + workspace;
    const previous = sessionStorage.getItem("rvz-manual-active");
    if (previous && previous !== workspace) sessionStorage.removeItem("rvz-manual-" + previous);
    sessionStorage.setItem("rvz-manual-active", workspace);
    prefs = JSON.parse(sessionStorage.getItem(storage) || "{}");
    prefs.backgrounds ??= {};
    const blank = {masks: [], map: "", styles: {}};
    selection = initial.background ? (prefs.backgrounds[initial.background] ??= blank) : blank;
    initialWorld = prefs.world;
    if (prefs.coordinates) inputs.forEach((input, index) => { input.value = prefs.coordinates[index]; });
    for (const input of inputs) input.addEventListener("input", () => {
      prefs.coordinates = inputs.map(field => field.value);
      save();
    });
    await nv.attachToCanvas(get("gl"));
    bindWorkspaceControls(nv);
    nv.onLocationChange = location => {
      if (!nv.volumes.length) return;
      prefs.world = Array.from(location.mm).slice(0, 3);
      if (prefs.world.every(Number.isFinite)) save();
      const rows = ["World (RAS mm)  " + prefs.world.map(value => Number(value.toFixed(3))).join(", ")];
      for (const sample of location.values) {
        if (names.has(sample.id) && visible.get(sample.id)?.visible !== false) {
          rows.push(names.get(sample.id) + "  " + sample.value);
        }
      }
      readout.textContent = rows.join("\n");
    };
    background.addEventListener("change", () => {
      const choice = background.value;
      background.value = state.background;
      if (choice) document.dispatchEvent(new CustomEvent("viewer-background", {detail: choice}));
    });
    map.addEventListener("change", () => {
      if (solo === selection.map) solo = null;
      selection.map = map.value;
      save();
      update({refresh: true});
    });
    masks.querySelector("summary").addEventListener("click", event => {
      if (!state.background) event.preventDefault();
    });
    document.addEventListener("viewer-layers-added", event => update({refresh: true, added: event.detail}));
    document.addEventListener("viewer-study-stale", () => {
      renderer.next();
      readout.textContent = "";
    });
    state = initial;
    listing();
    await update();
  } catch (error) {
    message.textContent = error.message;
  }
})();
