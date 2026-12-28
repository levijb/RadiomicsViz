"use strict";

(async () => {
  const get = id => document.getElementById(id);
  const message = get("manual-message");
  const background = get("manual-background"), map = get("manual-map"), masks = get("manual-masks");
  const collection = get("manual-map-collection");
  const maskOptions = get("manual-mask-options"), maskFiles = get("manual-mask-files");
  const panels = get("manual-layers"), scanHost = get("manual-scan");
  const inputs = ["r", "a", "s"].map(axis => get("world-" + axis));
  const beside = get("manual-compare");
  const readout = createWorkspaceReadout((_, id) => visible.get(id)?.visible !== false);
  const viewerOptions = {
    isNearestInterpolation: true, isForceMouseClickToVoxelCenters: true, isSliceMM: true,
    isColorbar: false, backColor: [0, 0, 0, 1], loadingText: "",
    crosshairWidth: 0.5, crosshairWidthUnit: "percent", crosshairColor: [1, 0, 0, 1],
  };
  const nv = createNiivue(viewerOptions);
  let setPaneReference;
  const renderer = createFrameRenderer(nv, null, null, {
    loadStarted: layer => { if (layer.kind === "image" || layer.sequence) setViewerLoading(true); },
    displayLayers: readout.setLayers,
    referenceChanged: volume => setPaneReference(volume),
    positionLost: text => { positionNotice = text; },
  });
  const nav = createFrameNavigation(nv, () => update(), true);
  const redrawStyles = scheduleLayerRedraw(nv);
  let workspace, storage, prefs, selection;
  // The sequence to inspect on its own, and the one that is shown that way.
  let solo = null, shownSolo = null;
  let state, visible = new Map(), initialWorld, displayedMap;
  let fileRequest = 0, shownFileRequest = 0;
  let backgroundReady = false, displayedNavigation;
  // What the last change reported, such as a failure or a lost position. The next change removes it.
  let positionNotice = "", changeNotice = "";
  // The map being loaded. Mask, frame and other changes made meanwhile must keep it.
  let pendingMap = null;
  const layerPanels = new Map();
  let colorBar, scan, compare, outlines, stale = false;
  // A locked range goes with the background, like its other choices.
  const mapLock = {
    get: () => selection.lock || null,
    set(range) {
      if (range) selection.lock = range;
      else delete selection.lock;
    },
  };

  async function request(url, options) {
    const response = await viewerFetch(url, options);
    if (!response.ok) throw new Error((await response.json()).message);
    return response;
  }

  function save() {
    sessionStorage.setItem(storage, JSON.stringify(prefs));
  }

  function report(text, severity) {
    changeNotice = text;
    setViewerNotice(message, text, severity);
  }

  function describe(layer) {
    if (!layer.affine) return layer.title;
    const [r, a, s] = layer.affine;
    const fmt = value => Number(value.toFixed(6));
    // Divide by the exact spacing. A rounded one makes an aligned image look tilted.
    const spacing = r.slice(0, 3).map((_, i) => Math.hypot(r[i], a[i], s[i]));
    const direction = layer.affine.map(row => row.slice(0, 3).map((n, i) => fmt(n / spacing[i])).join(" "));
    return layer.title + " · " + layer.size.join(" × ") + " · " + layer.units
      + "\nOrigin RAS " + [r[3], a[3], s[3]].map(fmt).join(", ")
      + "\nSpacing " + spacing.map(fmt).join(", ") + "\nOrientation\n" + direction.join("\n");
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
          || JSON.stringify(previous.map_collections) !== JSON.stringify(state.map_collections)
          || previous.files.length !== state.files.length || state.files.some((file, i) =>
            file.id !== previous.files[i].id || file.title !== previous.files[i].title))) listing();
      // A scan that is picked again while it is listed changes the choice, not the list.
      else if (selection) showBeside();
    }
    return inventory;
  }

  function maskCount() {
    get("manual-mask-count").textContent = selection.masks.length ? selection.masks.length + " selected" : "None";
  }

  function enableOverlays() {
    const alternate = state.files.some(file => file.kind === "image" && file.id !== state.background);
    setControlAvailable(background, backgroundReady || alternate);
    beside.disabled = !backgroundReady || !alternate;
    map.disabled = !backgroundReady;
    for (const control of document.querySelectorAll("[data-overlay], [data-ready]")) {
      setControlAvailable(control, backgroundReady);
    }
  }

  function styleFor(id) {
    return selection.styles[id] ??= {color: "", opacity: 0.65, visible: true};
  }

  function mapTitle(file, group) {
    return group === "loose" ? file.title : file.feature;
  }

  function describeDisplayedMap() {
    const layer = displayedMap;
    get("manual-map-displayed").hidden = !layer;
    if (!layer) return;
    const group = state.map_collections.find(group => group.id === selection.mapCollection);
    const name = group ? group.title + " · " + layer.name : layer.name;
    const description = get("manual-map-description");
    description.textContent = (styleFor(layer.id).visible ? "Displayed · " : "Hidden · ") + name;
    description.title = description.textContent;
  }

  function listMaps() {
    const groups = state.map_collections;
    const focused = groups.find(group => group.id === prefs.mapBrowser)
      || groups.find(group => group.id === selection.mapCollection) || groups[0];
    // Without a map to choose, the two lists only take room. "Add folder or file" stays.
    get("manual-map-folders").hidden = get("manual-map-choice").hidden = !groups.length;
    collection.replaceChildren(...(groups.length ? groups.map(group => new Option(group.title, group.id))
      : [new Option("No folders or files", "")]));
    collection.value = focused?.id || "";
    const entries = new Map(state.files.filter(file => file.kind === "map").map(file => [file.id, file]));
    map.options.length = 0;
    map.append(new Option("Select a map", ""), ...(focused?.maps || []).filter(id => entries.has(id))
      .map(id => new Option(mapTitle(entries.get(id), focused.id), id)));
    map.value = focused?.id === selection.mapCollection ? selection.map : "";
    describeDisplayedMap();
  }

  function showBeside() {
    // The list names the scan that is chosen to lie beside the background, if it is still offered.
    const offered = Array.from(beside.options).some(option => option.value && option.value === selection.compare);
    beside.value = offered ? selection.compare : "";
  }

  function listing() {
    const files = state.files;
    // A workspace always keeps a background once it has one. Clear workspace removes it.
    const none = new Option("None", "");
    none.disabled = none.hidden = Boolean(state.background);
    background.replaceChildren(none, ...files.filter(file => file.kind === "image")
      .map(file => new Option(file.title, file.id)));
    background.value = state.background || "";
    // Any other picked scan can be shown beside the background.
    const others = files.filter(file => file.kind === "image" && file.id !== state.background);
    beside.replaceChildren(new Option("None", ""), ...others.map(file => new Option(file.title, file.id)));
    showBeside();
    listMaps();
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
    let afterFailure = false;
    try {
      await request(chooseURL(layer) + "&same_order=1", {method: "POST"});
    } catch (error) {
      report(error.message, "error");
      afterFailure = true;
    }
    await update({afterFailure});
  }

  function makeButton(name, action, attribute) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = name;
    button.addEventListener("click", action);
    if (attribute) button.setAttribute(attribute, "");
    return button;
  }

  function arrange(parent, nodes) {
    // Leave the elements that stay in place: moving one drops its focus and ends a drag.
    for (const child of [...parent.children]) if (!nodes.includes(child)) child.remove();
    nodes.forEach((node, index) => {
      if (parent.children[index] !== node) parent.insertBefore(node, parent.children[index] || null);
    });
  }

  function toneChanged({drag, save: store}) {
    if (drag) return redrawStyles.beginDrag(drag);
    redrawStyles.schedule();
    showColorBar();
    if (store) save();
  }

  function showColorBar() {
    // The map on display, or else the scan.
    const map = displayedMap && styleFor(displayedMap.id).visible && layerPanels.get(displayedMap.id)?.tone;
    const [item, tone] = map?.look ? [displayedMap, map] : [scan.item, scan.tone];
    colorBar.show(tone.look ? {id: item.volume.id, volume: item.volume, name: item.name, look: tone.look} : null);
  }

  function showOutlines() {
    // The masks on display whose style is Outline.
    outlines.set(Array.from(layerPanels.values(), panel => panel.outlined()).filter(Boolean));
  }

  function createScanPanel() {
    // The background's own panel. An overlay that is inspected on its own takes its place.
    const node = document.createElement("fieldset");
    const title = document.createElement("legend");
    const tone = createToneControls({nv, changed: toneChanged});
    node.append(title, tone.node);
    const panel = {
      tone, item: null,
      show(base, item) {
        panel.item = item;
        if (item) title.textContent = base.title;
        const shown = Boolean(item) && tone.show(item, styleFor(base.id), base.title);
        if (!shown) tone.hide();
        arrange(scanHost, shown ? [node] : []);
      },
    };
    return panel;
  }

  function createPanel(id) {
    // One panel per layer, kept for as long as the layer is listed.
    const style = styleFor(id);
    const node = document.createElement("fieldset");
    node.dataset.layer = id;
    const title = document.createElement("legend");
    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.textContent = "Spatial geometry information";
    const geometry = document.createElement("pre");
    details.append(summary, geometry);
    const relationship = document.createElement("p");
    relationship.className = "manual-relationship";
    const warning = document.createElement("p");
    warning.className = "layer-warning";
    warning.setAttribute("role", "status");
    let layer, item, config, updateColors;
    const confirm = makeButton("Confirm same-order frames", () => confirmOrder(layer), "data-confirm-order");
    const inspect = makeButton("", () => {
      solo = solo === id ? null : id;
      update();
    });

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
    const amount = document.createElement("output");
    const opacityRow = document.createElement("span");
    opacityRow.className = "results-range";
    opacityRow.append(range, amount);
    opacity.append(document.createTextNode("Opacity"), opacityRow);
    const color = document.createElement("div"), legend = document.createElement("div");
    legend.className = "label-legend";
    const tone = createToneControls({nv, changed: toneChanged, lock: mapLock});
    const lines = createOutlineControls(store => {
      showOutlines();
      if (store) save();
    });
    const shown = document.createElement("div");
    shown.className = "layer-show";
    shown.append(visibility, lines.pair);
    controls.append(shown, opacity, color, legend, lines.node, tone.node);

    function apply(value) {
      const rgb = applyColor(item, config, value);
      if (rgb) {
        labelLegend(legend, item, rgb);
        tone.hide();
        // On its own, a mask has no tissue under it to show, and NiiVue paints the first layer everywhere.
        if (item.overlay) lines.show(style, layer.title);
        else lines.hide();
      } else {
        lines.hide();
        tone.show(item, style, layer.title);
      }
    }
    function applyOpacity() {
      item.volume.opacity = style.visible ? style.opacity : 0;
      amount.value = style.opacity.toFixed(2);
    }
    function updateOpacity(refreshReadout = false) {
      applyOpacity();
      redrawStyles.schedule(refreshReadout);
    }
    check.addEventListener("change", () => {
      style.visible = check.checked;
      updateOpacity(true);
      describeDisplayedMap();
      showColorBar();
      showOutlines();
      save();
    });
    range.addEventListener("pointerdown", redrawStyles.beginDrag);
    range.addEventListener("input", () => {
      style.opacity = range.valueAsNumber;
      updateOpacity();
      if (style.outline) showOutlines();
    });
    range.addEventListener("change", save);

    function show(base, shownLayer, shownItem, allowsPair, issue) {
      layer = shownLayer;
      const rows = [title, details];
      title.textContent = layer.title;
      geometry.textContent = describe(base) + "\n\n" + describe(layer) + gridDetails(layer);
      relationship.textContent = issue || (layer.error && solo !== id)
        ? "Overlay unavailable — " + (issue || layer.error)
        : solo === id ? "Inspecting independently"
          : allowsPair && layer.sequence && !layer.same_order
            ? layer.can_pair ? "Confirm same-order frame correspondence before displaying."
              : "No matching frame correspondence. Inspect this sequence independently."
            : "";
      if (relationship.textContent) rows.push(relationship);
      const text = allowsPair && !layer.error && gridWarning(layer, shownItem?.classification) || "";
      if (warning.textContent !== text) warning.textContent = text;
      if (text) rows.push(warning);
      const canConfirm = allowsPair && !layer.error && layer.sequence && layer.can_pair && !layer.same_order;
      const confirmed = !canConfirm && document.activeElement === confirm;
      if (canConfirm) rows.push(confirm);
      inspect.textContent = solo === id ? "Return to background" : "Inspect independently";
      if (layer.sequence) rows.push(inspect);
      if (shownItem) {
        item = shownItem;
        const ordinal = state.files.filter(file => file.kind === "labels").findIndex(file => file.id === id);
        config = colorChoices(nv, item, Math.max(0, ordinal));
        const selected = config.choices.some(choice => choice.id === style.color) ? style.color : config.fallback;
        range.setAttribute("aria-label", layer.title + " opacity");
        if (updateColors) updateColors(config, selected, layer.title);
        else {
          updateColors = colorMenu(color, layer.title, config, selected, value => {
            style.color = value;
            apply(value);
            save();
            nv.updateGLVolume();
            showColorBar();
            showOutlines();
          });
        }
        apply(selected);
        applyOpacity();
        rows.push(controls);
      } else {
        item = null;
        tone.hide();
      }
      arrange(node, rows);
      if (confirmed) inspect.focus({preventScroll: true});
    }
    // What to outline of this layer, if it is a mask on display in that style.
    const outlined = () => (item?.classification && item.overlay && style.outline && style.visible
      ? {volume: item.volume, width: style.outlineWidth ?? 2, opacity: style.opacity, color: item.slotColor} : null);
    return {node, show, tone, outlined};
  }

  function showPanels(rows) {
    const ids = rows.map(([, layer]) => layer.id);
    for (const id of layerPanels.keys()) if (!ids.includes(id)) layerPanels.delete(id);
    arrange(panels, rows.map(row => {
      const id = row[1].id;
      if (!layerPanels.has(id)) layerPanels.set(id, createPanel(id));
      const panel = layerPanels.get(id);
      panel.show(...row);
      return panel.node;
    }));
  }

  function showCompare(files, first) {
    // `first` is what the first viewer shows: the background, or an overlay that is inspected on its own.
    const other = files.files.find(file => file.id === selection.compare && file.kind === "image"
      && file.id !== files.background);
    if (!other) return compare.hide();
    const failed = error => {
      // A page that is going away, or whose study another tab replaced, keeps the choice for its next visit.
      if (stale || error.name === "AbortError" || selection.compare !== other.id) return;
      // Not chosen any more, so that the next change does not ask for it again.
      compare.hide();
      delete selection.compare;
      beside.value = "";
      save();
      report(other.title + " — " + error.message, "error");
    };
    if (other.error) return failed(new Error(other.error));
    compare.show({
      layer: other, url: "/api/files/" + other.id + "?revision=" + other.revision + "&frame=0&beside=1",
      settings: styleFor(other.id), beside: first.title,
    }).catch(failed);
  }

  function restoreNavigation() {
    if (!displayedNavigation) {
      nav.failed();
      return;
    }
    nav.choose(displayedNavigation.layer, Boolean(shownSolo));
    nav.display(displayedNavigation.frame);
  }

  async function update({added = null, mapChoice, group, afterFailure = false} = {}) {
    const render = renderer.next();
    if (added?.kind === "labels") {
      selection.masks = [...new Set([...selection.masks, ...added.added])];
      listing();
      save();
    }
    const wanted = added?.kind === "map" ? {id: added.added[0], group: added.collection}
      : mapChoice !== undefined ? {id: mapChoice, group}
        : pendingMap || {id: selection.map, group: selection.mapCollection};
    const mapId = wanted.id, groupId = mapId ? wanted.group : "";
    const selectingMap = mapId !== selection.map || groupId !== selection.mapCollection;
    pendingMap = selectingMap ? wanted : null;
    const nextSolo = selectingMap && solo === selection.map ? null : solo;
    try {
      const files = await fileList([mapId, ...selection.masks, selection.compare]);
      if (!render.current()) return;
      const base = files.files.find(file => file.id === files.background);
      if (!base) {
        nav.choose(null);
        return;
      }
      if (base.error) throw new Error(base.error);
      const selected = [mapId, ...selection.masks]
        .map(id => files.files.find(file => file.id === id)).filter(Boolean)
        .map(file => file.kind === "map" ? {...file, title: mapTitle(file, groupId)} : file);
      const independent = selected.find(layer => layer.id === nextSolo);
      const driver = independent || base;
      const frame = nav.choose(driver, Boolean(independent));
      nav.pending();
      const drawn = [await render.load(driver, chooseURL(driver, frame, Boolean(independent)), false)];
      if (!render.current()) return;
      const next = new Map();
      const rows = [];
      let mapOverlay;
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
          if (item && paired) {
            if (layer.kind === "map") mapOverlay = item;
            else drawn.push(item);
          }
          if (item) next.set(item.volume.id, styleFor(layer.id));
        }
        if (selectingMap && layer.id === mapId && (issue || layer.error)) {
          report(layer.title + " — " + (issue || layer.error) + ". Choose another map.", "error");
          // Draw the previous map with any mask or frame change that this choice had overtaken.
          pendingMap = null;
          // This attempt may have switched from an independently inspected sequence to the background.
          if (displayedNavigation && displayedNavigation.layer.id !== driver.id) restoreNavigation();
          return await update({afterFailure: true});
        }
        rows.push([base, layer, item, !independent, issue]);
      }
      // Keep control order independent of the compositing stack.
      if (mapOverlay) drawn.push(mapOverlay);
      redrawStyles.cancel();
      const world = initialWorld;
      initialWorld = null;
      if (selectingMap) {
        selection.map = mapId;
        selection.mapCollection = groupId;
        pendingMap = null;
        solo = nextSolo;
        setViewerNotice(message, "");
        save();
      }
      visible = next;
      displayedMap = drawn.find(layer => layer.kind === "map");
      listMaps();
      showPanels(rows);
      scan.show(base, independent ? null : drawn[0]);
      showColorBar();
      positionNotice = "";
      if (render.commit(drawn, world)) {
        showOutlines();
        shownSolo = independent?.id ?? null;
        backgroundReady = true;
        enableOverlays();
        if (positionNotice) report(positionNotice, "warning");
        else if (!afterFailure && changeNotice && message.textContent === changeNotice) report("");
        displayedNavigation = {layer: driver, frame};
        nav.display(frame);
        showCompare(files, driver);
      }
    } catch (error) {
      if (!render.current()) return;
      pendingMap = null;
      solo = shownSolo;
      report(error.message, "error");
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
    const blank = {masks: [], map: "", mapCollection: "", styles: {}};
    // The overlays that a command line named are on display until the user chooses otherwise.
    const opened = initial.opened;
    if (opened && opened.background === initial.background) {
      Object.assign(blank, {masks: [...opened.masks], map: opened.map, mapCollection: opened.map ? "loose" : ""});
    }
    selection = initial.background ? (prefs.backgrounds[initial.background] ??= blank) : blank;
    selection.mapCollection ??= initial.map_collections.find(group => group.maps.includes(selection.map))?.id || "";
    initialWorld = prefs.world;
    if (prefs.coordinates) inputs.forEach((input, index) => { input.value = prefs.coordinates[index]; });
    for (const input of inputs) input.addEventListener("input", () => {
      prefs.coordinates = inputs.map(field => field.value);
      save();
    });
    await nv.attachToCanvas(get("gl"));
    setPaneReference = bindWorkspaceControls(nv, {
      initialZoom: prefs.zoom ?? 1,
      onZoom: scale => { prefs.zoom = scale; save(); },
      beside: () => compare?.partner(nv),
    });
    compare = createCompareView({viewer: nv, options: viewerOptions, onValue: readout.setBeside, onTone: save});
    capFadeOpacity(nv);
    outlines = createOutlines(nv);
    colorBar = createColorBar(nv);
    createPictureSaver({viewer: nv, compare, colorBar});
    createShortcuts({viewer: nv, compare});
    scan = createScanPanel();
    // The right mouse button and a double-click set the first layer's contrast.
    nv.onIntensityChange = volume => {
      const tones = [scan.tone, ...Array.from(layerPanels.values(), panel => panel.tone)];
      tones.find(tone => tone.volume === volume)?.adopt(volume.cal_min, volume.cal_max);
    };
    nv.onLocationChange = location => {
      if (!nv.volumes.length) return;
      const world = Array.from(location.mm).slice(0, 3);
      if (world.every((value, i) => Number.isFinite(value)) && world.some((value, i) => value !== prefs.world?.[i])) {
        prefs.world = world;
        save();
      }
      readout.show(location);
      colorBar.locate(location);
      compare.locate(location);
    };
    beside.addEventListener("change", () => {
      selection.compare = beside.value;
      save();
      update();
    });
    background.addEventListener("change", () => {
      const choice = background.value;
      background.value = state.background;
      if (choice) document.dispatchEvent(new CustomEvent("viewer-background", {detail: choice}));
    });
    collection.addEventListener("change", () => {
      prefs.mapBrowser = collection.value;
      listMaps();
      save();
    });
    map.addEventListener("change", () => {
      const mapChoice = map.value, group = collection.value;
      map.value = group === selection.mapCollection ? selection.map : "";
      update({mapChoice, group});
    });
    get("manual-map-clear").addEventListener("click", () => update({mapChoice: ""}));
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
    // Under the lists of maps, or under the heading where there are none yet.
    bindViewerPopup(addMap, get("manual-map-actions"), undefined, get("manual-map-area"));
    get("manual-map-shortcut").addEventListener("click", () => addMap.click());
    document.addEventListener("viewer-layers-added", event => {
      const added = event.detail;
      if (added.collection) {
        prefs.mapBrowser = added.collection;
        if (state.map_collections.some(group => group.id === prefs.mapBrowser)) listMaps();
        save();
      }
      if (added.kind === "map-folder") {
        // Indexing a folder never selects or decodes an overlay.
        fileList().then(() => collection.focus()).catch(error => setViewerNotice(message, error.message, "error"));
      } else {
        if (added.kind === "compare") {
          [selection.compare] = added.added;
          save();
        }
        update({added});
      }
    });
    document.addEventListener("viewer-study-stale", () => {
      stale = true;
      shownFileRequest = ++fileRequest;
      renderer.next();
      pendingMap = null;
      displayedMap = undefined;
      describeDisplayedMap();
      readout.clear();
      colorBar.show(null);
      setViewerLoading(false);
    });
    listing();
    await update();
  } catch (error) {
    setViewerNotice(message, error.message, "error");
    setViewerLoading(false);
  }
})();
