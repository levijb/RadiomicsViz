"use strict";

(async () => {
  const get = id => document.getElementById(id);
  const message = get("manual-message");
  const background = get("manual-background"), map = get("manual-map"), masks = get("manual-masks");
  const maskOptions = get("manual-mask-options"), maskFiles = get("manual-mask-files");
  const panels = get("manual-layers");
  const inputs = ["r", "a", "s"].map(axis => get("world-" + axis));
  const readout = createWorkspaceReadout((_, id) => visible.get(id)?.visible !== false);
  const nv = new niivue.Niivue({
    isNearestInterpolation: true, isForceMouseClickToVoxelCenters: true, isSliceMM: true,
    isColorbar: false, backColor: [0, 0, 0, 1], loadingText: "",
    crosshairWidth: 0.5, crosshairWidthUnit: "percent", crosshairColor: [1, 0, 0, 1],
  });
  const renderer = createFrameRenderer(nv, null, null, {
    loadStarted: layer => { if (layer.kind === "image") setViewerLoading(true); },
    displayLayers: readout.setLayers,
  });
  const nav = createFrameNavigation(nv, () => update(), true);
  let workspace, storage, prefs, selection, solo = null;
  let state, visible = new Map(), initialWorld;
  let fileRequest = 0, shownFileRequest = 0;
  let backgroundReady = false, displayedNavigation;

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

  async function fileList(ids = []) {
    const ticket = ++fileRequest;
    const query = new URLSearchParams();
    for (const id of new Set(ids.filter(Boolean))) query.append("layer", id);
    const inventory = await (await request("/api/files" + (query.size ? "?" + query : ""))).json();
    if (ticket > shownFileRequest) {
      const previous = state;
      shownFileRequest = ticket;
      state = inventory;
      // A newer mask or frame change can supersede the render that requested the inventory.
      if (selection && (!previous || previous.background !== state.background
          || previous.files.length !== state.files.length || state.files.some((file, i) =>
            file.id !== previous.files[i].id || file.title !== previous.files[i].title))) listing();
    }
    return inventory;
  }

  function maskCount() {
    get("manual-mask-count").textContent = selection.masks.length ? selection.masks.length + " selected" : "None";
  }

  function enableOverlays() {
    const alternate = state.files.some(file => file.kind === "image" && file.id !== state.background);
    background.disabled = !backgroundReady && !alternate;
    map.disabled = !backgroundReady;
    for (const control of document.querySelectorAll("[data-overlay], [data-ready]")) {
      control.disabled = !backgroundReady;
    }
  }

  function styleFor(id) {
    return selection.styles[id] ??= {color: "", opacity: 0.65, visible: true};
  }

  function listing() {
    const files = state.files;
    background.replaceChildren(new Option("None", ""), ...files.filter(file => file.kind === "image")
      .map(file => new Option(file.title, file.id)));
    background.value = state.background || "";
    map.options.length = 0;
    map.append(new Option("None", ""), ...files.filter(file => file.kind === "map")
      .map(file => new Option(file.title, file.id)));
    map.value = selection.map;
    maskCount();
    maskFiles.replaceChildren();
    for (const file of files.filter(file => file.kind === "labels")) {
      const label = document.createElement("label");
      const input = document.createElement("input");
      label.className = "results-check";
      input.type = "checkbox";
      input.checked = selection.masks.includes(file.id);
      input.addEventListener("change", () => {
        selection.masks = input.checked ? [...selection.masks, file.id] : selection.masks.filter(id => id !== file.id);
        if (solo === file.id && !input.checked) solo = null;
        maskCount();
        save();
        update();
      });
      label.append(input, document.createTextNode(file.title));
      maskFiles.append(label);
    }
    enableOverlays();
  }

  function chooseURL(layer, frame = 0, independent = false) {
    const revision = independent ? layer.standalone_revision : layer.revision;
    return "/api/files/" + layer.id + "?revision=" + revision + "&frame=" + frame
      + (independent ? "&independent=1" : "");
  }

  async function confirmOrder(layer) {
    try {
      await request(chooseURL(layer) + "&same_order=1", {method: "POST"});
    } catch (error) {
      setViewerNotice(message, error.message);
    }
    await update();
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
    summary.textContent = "Spatial geometry information";
    const geometry = document.createElement("pre");
    geometry.textContent = describe(base) + "\n\n" + describe(layer) + gridDetails(layer);
    details.append(summary, geometry);
    panel.append(details);
    const relationship = document.createElement("p");
    relationship.className = "manual-relationship";
    if (issue || (layer.error && solo !== layer.id)) {
      relationship.textContent = "Overlay unavailable — " + (issue || layer.error);
    } else if (solo === layer.id) {
      relationship.textContent = "Inspecting independently";
    } else if (allowsPair && layer.sequence && !layer.same_order) {
      relationship.textContent = layer.can_pair ? "Confirm same-order frame correspondence before displaying."
        : "No matching frame correspondence. Inspect this sequence independently.";
    }
    if (relationship.textContent) panel.append(relationship);
    const warning = allowsPair && !layer.error && gridWarning(layer, item?.classification);
    if (warning) {
      const notice = document.createElement("p");
      notice.className = "layer-warning";
      notice.setAttribute("role", "status");
      notice.textContent = warning;
      panel.append(notice);
    }
    if (allowsPair && !layer.error && layer.sequence && layer.can_pair && !layer.same_order) {
      panel.append(makeButton("Confirm same-order frames", () => confirmOrder(layer), "data-confirm-order"));
    }
    if (layer.sequence) {
      const button = makeButton(solo === layer.id ? "Return to background" : "Inspect independently", () => {
        solo = solo === layer.id ? null : layer.id;
        update();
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

  function restoreNavigation() {
    if (!displayedNavigation) {
      nav.failed();
      return;
    }
    nav.choose(displayedNavigation.layer);
    nav.display(displayedNavigation.frame);
  }

  async function update({added = null, mapChoice = selection.map} = {}) {
    const render = renderer.next();
    if (added?.kind === "labels") {
      selection.masks = [...new Set([...selection.masks, ...added.added])];
      listing();
      save();
    }
    const mapId = added?.kind === "map" ? added.added[0] : mapChoice;
    const selectingMap = mapId !== selection.map;
    const nextSolo = selectingMap && solo === selection.map ? null : solo;
    try {
      const files = await fileList([mapId, ...selection.masks]);
      if (!render.current()) return;
      const base = files.files.find(file => file.id === files.background);
      if (!base) {
        nav.choose(null);
        return;
      }
      if (base.error) throw new Error(base.error);
      const selected = [mapId, ...selection.masks]
        .map(id => files.files.find(file => file.id === id)).filter(Boolean);
      const independent = selected.find(layer => layer.id === nextSolo);
      const driver = independent || base;
      const frame = nav.choose(driver);
      nav.pending();
      const drawn = [await render.load(driver, chooseURL(driver, frame, Boolean(independent)), false)];
      if (!render.current()) return;
      const next = new Map();
      const nodes = [];
      for (const layer of selected) {
        let item, issue;
        const paired = !independent && !layer.error && (!layer.sequence || layer.same_order);
        const checkNewSequence = selectingMap && layer.id === mapId && layer.sequence && !layer.error;
        if (paired || layer === independent || checkNewSequence) {
          try {
            if (layer === independent) item = drawn[0];
            else if (paired) item = await render.load(layer, chooseURL(layer, layer.sequence ? frame : 0), true);
            else await render.load(layer, chooseURL(layer, 0, true), false);
          } catch (error) {
            issue = error.message;
          }
          if (!render.current()) return;
          if (item && paired) drawn.push(item);
          if (item) next.set(item.volume.id, styleFor(layer.id));
        }
        if (selectingMap && layer.id === mapId && (issue || layer.error)) {
          setViewerNotice(message, layer.title + " — " + (issue || layer.error) + ". Choose another map.");
          restoreNavigation();
          return;
        }
        nodes.push(renderPanel(base, layer, item, !independent, issue));
      }
      const world = initialWorld;
      initialWorld = null;
      if (selectingMap) {
        selection.map = mapId;
        map.value = mapId;
        solo = nextSolo;
        setViewerNotice(message, "");
        save();
      }
      visible = next;
      panels.replaceChildren(...nodes);
      if (render.commit(drawn)) {
        backgroundReady = true;
        enableOverlays();
        if (world) {
          const fraction = nv.mm2frac(world, 0, true);
          if (insideVolume(fraction)) {
            nv.scene.crosshairPos = fraction;
            nv.drawScene();
            nv.createOnLocationChange();
          }
        }
        displayedNavigation = {layer: driver, frame};
        nav.display(frame);
      }
    } catch (error) {
      if (!render.current()) return;
      setViewerNotice(message, error.message);
      restoreNavigation();
    } finally {
      if (render.current()) setViewerLoading(false);
    }
  }

  try {
    const initial = await fileList();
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
      readout.show(location);
    };
    background.addEventListener("change", () => {
      const choice = background.value;
      background.value = state.background;
      if (choice) document.dispatchEvent(new CustomEvent("viewer-background", {detail: choice}));
    });
    map.addEventListener("change", () => {
      const mapChoice = map.value;
      map.value = selection.map;
      update({mapChoice});
    });
    const none = get("manual-mask-none");
    bindViewerPopup(masks, maskOptions, () => maskFiles.querySelector("input:checked") || none);
    none.addEventListener("click", () => {
      maskOptions.hidePopover();
      masks.focus();
      if (!selection.masks.length) return;
      if (selection.masks.includes(solo)) solo = null;
      selection.masks = [];
      for (const checkbox of maskFiles.querySelectorAll("input")) checkbox.checked = false;
      maskCount();
      save();
      update();
    });
    const addMap = get("manual-map-add");
    bindViewerPopup(addMap, get("manual-map-actions"), undefined, addMap.parentElement);
    get("manual-map-shortcut").addEventListener("click", () => addMap.click());
    document.addEventListener("viewer-layers-added", event => update({added: event.detail}));
    document.addEventListener("viewer-study-stale", () => {
      shownFileRequest = ++fileRequest;
      renderer.next();
      readout.clear();
      setViewerLoading(false);
    });
    listing();
    await update();
  } catch (error) {
    setViewerNotice(message, error.message);
    setViewerLoading(false);
  }
})();
