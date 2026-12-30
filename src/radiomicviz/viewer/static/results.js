"use strict";

(async function () {
  const get = id => document.getElementById(id);
  const canvas = get("gl");
  const picker = createZoneSelection(canvas);
  const regions = get("results-region"), images = get("results-image"), overlays = get("results-overlay");
  const rois = get("results-roi"), independent = get("independent-overlay"), compares = get("results-compare");
  const refresh = get("results-rescan"), message = get("results-message");
  const report = get("results-report"), info = get("results-info");
  let reportSelection = 0;
  const layerStyles = get("results-layer-styles");
  const reports = new Set(["recorded_qc", "summary", "provenance"]);
  const blind = document.body.dataset.blind === "true";
  let results, region;
  const readout = createWorkspaceReadout(item =>
    Array.from(styles.values()).find(style => style.item?.volume === item.volume)?.visible.checked !== false);
  const styles = new Map(Array.from(layerStyles.querySelectorAll("[data-results-layer]"), fieldset => [
    fieldset.dataset.resultsLayer, {
      fieldset, visible: fieldset.querySelector("[data-visible]"),
      opacity: fieldset.querySelector("[data-opacity]"), color: fieldset.querySelector("[data-color]"),
      output: fieldset.querySelector("output"),
    },
  ]));
  // Each layer's contrast and threshold, for as long as the page is open.
  const tones = new Map();
  let lockedRange = null, colorBar, compare, outlines;
  let displayed = new Map(), lastView, setPaneReference, positionNotice = "";
  // "listing": the page is waiting for a file list that it will show. "roiOff": the user chose None.
  let listing = false, roiOff = false;
  let inventories = Promise.resolve();
  const viewerOptions = {
    isNearestInterpolation: true, isForceMouseClickToVoxelCenters: true, isSliceMM: true,
    isColorbar: false, crosshairWidth: 0.5, crosshairWidthUnit: "percent",
    backColor: [0, 0, 0, 1], loadingText: "", crosshairColor: [1, 0, 0, 1],
  };
  const nv = createNiivue(viewerOptions);
  const renderer = createFrameRenderer(nv, null, null, {
    loadStarted: () => { if (!nav.playing) setViewerLoading(true); },
    displayLayers: readout.setLayers,
    referenceChanged: volume => setPaneReference(volume),
    positionLost: text => { positionNotice = text; },
  });
  const nav = createFrameNavigation(nv, () => renderVolumes(), true);
  const curves = createSeriesControls(nv, nav);
  const redrawStyles = scheduleLayerRedraw(nv);

  function toneChanged({drag}) {
    if (drag) return redrawStyles.beginDrag(drag);
    redrawStyles.schedule();
    showColorBar();
  }
  for (const [key, style] of styles) {
    style.tone = createToneControls({nv, changed: toneChanged, lock: key === "overlay"
      ? {get: () => lockedRange, set: range => { lockedRange = range; }} : null});
    style.fieldset.querySelector("[data-tone]").append(style.tone.node);
    style.lines = createOutlineControls(() => showOutlines());
    style.grid = createGridDetails();
    style.fieldset.querySelector("legend").after(style.grid.node);
    style.fieldset.querySelector("[data-outline]").append(style.lines.node);
    style.fieldset.querySelector(".layer-show").append(style.lines.pair);
  }

  function showOutlines() {
    // The masks on display whose style is Outline.
    outlines?.set(Array.from(styles.values(), style => {
      const item = style.item;
      const settings = item?.classification && item.overlay && style.visible.checked && toneOf(item.id);
      return settings?.outline ? {volume: item.volume, width: settings.outlineWidth ?? 2,
        opacity: Number(style.opacity.value), color: item.slotColor} : null;
    }).filter(Boolean));
  }

  function showColorBar() {
    // The overlay if it is a map on display, or else the background.
    const key = ["overlay", "image"].find(key => styles.get(key).tone.look && styles.get(key).visible.checked);
    const item = key && displayed.get(key);
    colorBar?.show(item ? {id: item.volume.id, volume: item.volume, name: item.name, look: styles.get(key).tone.look}
      : null);
  }

  function toneOf(id) {
    const key = region.id + "/" + id;
    if (!tones.has(key)) tones.set(key, {});
    return tones.get(key);
  }

  function chooseCompare() {
    // Another image of the same visit and coordinate space can be shown beside the background.
    const image = region?.layers.find(layer => layer.id === images.value && layer.availability === "present");
    const choices = image ? region.layers.filter(layer => layer.role === "image" && layer.id !== image.id
      && layer.availability === "present" && !layer.sequence && layer.space === image.space) : [];
    options(compares, choices, "None");
    get("results-compare-control").hidden = !choices.length;
  }

  function showCompare(image) {
    const layer = image && region.layers.find(layer => layer.id === compares.value);
    if (!layer) return compare.hide();
    compare.show({
      layer, url: layerUrl(layer) + "?revision=" + layer.revision + "&frame=0",
      settings: toneOf(layer.id), beside: image.name,
    }).catch(error => {
      // Another choice made meanwhile is not this one's to undo.
      if (error.name === "AbortError" || compares.value !== layer.id) return;
      compare.hide();
      compares.value = "";
      setViewerNotice(message, layer.name + " — " + error.message, "error");
    });
  }

  function applyOpacity(style, item) {
    style.output.value = Number(style.opacity.value).toFixed(2);
    const opacity = style.visible.checked ? Number(style.opacity.value) : 0;
    if (item.volume.opacity !== opacity) item.volume.opacity = opacity;
  }

  function applyLayerStyle(key, item) {
    const style = styles.get(key);
    style.fieldset.hidden = !item;
    if (!item) {
      style.item = null;
      style.color.replaceChildren();
      style.tone.hide();
      style.lines.hide();
      return;
    }
    // Keep hidden volumes on the same physical grid and frame as visible volumes.
    const config = colorChoices(nv, item, key === "roi" ? 1 : 0);
    const selected = config.choices.some(choice => choice.id === style.selected) ? style.selected : config.fallback;
    const apply = value => {
      const color = applyColor(item, config, value);
      if (!color) {
        style.lines.hide();
        style.tone.show(item, toneOf(item.id), item.name);
        return;
      }
      style.tone.hide();
      // On its own, a mask has no tissue under it to show, and NiiVue paints the first layer everywhere.
      if (item.overlay) style.lines.show(toneOf(item.id), item.name);
      else style.lines.hide();
      if (key === "overlay") labelLegend(get("results-legend"), item, color, item.recorded);
    };
    if (style.item !== item) {
      style.grid.text.textContent = describeGrid(volumeGrid(item.name, item.volume));
      style.item = item;
      colorMenu(style.color, item.name, config, selected, value => {
        style.selected = value;
        apply(value);
        nv.updateGLVolume();
        showColorBar();
        showOutlines();
      });
    }
    apply(selected);
    applyOpacity(style, item);
  }

  async function request(url, options) {
    const response = await viewerFetch(url, options);
    if (!response.ok) throw new Error((await response.json()).message || "Could not read the artifact.");
    return response;
  }

  // Refresh and reconnect both replace the file list. One request at a time, so the last answer is the newest.
  function readInventory(options) {
    const reading = inventories.then(async () => {
      results = await (await request("/api/results", options)).json();
    });
    inventories = reading.catch(() => {});
    return reading;
  }

  function options(select, layers, placeholder) {
    const previous = select.value;
    select.replaceChildren(new Option(placeholder, ""), ...layers.map(layer => {
      const extra = layer.availability === "present" ? "" : " (" + layer.availability + ")";
      return new Option(layer.name + extra, layer.id);
    }));
    if (layers.some(layer => layer.id === previous)) select.value = previous;
  }

  function clearReport() {
    reportSelection++;
    report.textContent = "";
    report.hidden = true;
  }

  function listFiles() {
    const table = get("results-files").tBodies[0];
    table.replaceChildren();
    clearReport();
    for (const [scope, files] of [["run", results.artifacts], [region?.id, region?.layers || []]]) {
      for (const file of files) {
        const row = table.insertRow();
        const name = row.insertCell();
        name.textContent = file.name;
        const role = row.insertCell();
        role.textContent = file.role;
        row.insertCell().textContent = file.availability;
        if (!blind && reports.has(file.role) && file.availability === "present") {
          const open = document.createElement("button");
          open.textContent = file.name;
          open.addEventListener("click", async () => {
            const selection = ++reportSelection;
            report.hidden = false;
            report.textContent = "";
            report.scrollIntoView({block: "nearest"});
            try {
              const data = await (await request("/api/results/report/" + scope + "/" + file.id)).json();
              if (selection === reportSelection) report.textContent = data.text;
            } catch (error) {
              if (selection === reportSelection) report.textContent = error.message;
            }
          });
          name.replaceChildren(open);
        }
        if (file.reconnectable) {
          const lines = [
            file.producer_fingerprint && "Expected SHA-256 " + file.producer_fingerprint.sha256,
            file.export_observation,
            ...(file.producer_claims || []).map(claim => claim.record + " · " + claim.sha256),
            ...(file.producer_issues || []).map(issue => issue.record + " · " + issue.reason),
          ].filter(Boolean);
          if (lines.length) {
            const detail = document.createElement("details");
            const title = document.createElement("summary");
            title.textContent = "Source evidence";
            detail.append(title);
            for (const line of lines) {
              const info = document.createElement("div");
              info.textContent = line;
              detail.append(info);
            }
            role.append(detail);
          }
        }
      }
    }
  }

  document.addEventListener("viewer-study-stale", () => {
    renderer.next();
    picker.setLayer(null);
    clearReport();
    readout.clear();
    colorBar?.show(null);
    setViewerLoading(false);
  });

  function frameMap(layer, image) {
    return image && layer?.frame_map?.source === image.id ? layer.frame_map.overlay_frame_by_source_frame : null;
  }

  function layerUrl(layer) {
    return "/api/results/" + region.id + "/layer/" + layer.id;
  }

  async function draw(render, layer, frame, background = null) {
    const query = "?revision=" + layer.revision + (background
      ? "&background=" + background.id + "&source_frame=" + frame + "&source_revision=" + background.revision
      : "&frame=" + frame);
    const item = await render.load(layer, layerUrl(layer) + query, Boolean(background));
    return item && {...item, role: layer.role, recorded: layer.labels};
  }

  function displayVolumes(render, drawn, active, world = null) {
    redrawStyles.cancel();
    displayed = active;
    get("results-legend").textContent = "";
    for (const key of styles.keys()) applyLayerStyle(key, displayed.get(key));
    showColorBar();
    if (render.commit(drawn, world, JSON.stringify(region?.key.slice(0, 2)))) showOutlines();
  }

  function currentPosition() {
    if (lastView?.driver && nv.volumes.length) {
      return {driverId: lastView.driver.id, frame: lastView.frame,
        world: nv.frac2mm(nv.scene.crosshairPos, 0, true)};
    }
    return null;
  }

  function showRenderNotices(issues = [], notes = []) {
    setViewerNotice(message, (issues.length ? issues : notes).join(" "), issues.length ? "warning" : "info");
    setViewerNotice(info, issues.length ? notes.join(" ") : "");
  }

  async function renderVolumes({rollbackImage = false, fresh = false, position = null, notice = ""} = {}) {
    const render = renderer.next({fresh});
    picker.setLayer(null);
    showRenderNotices(notice ? [notice] : []);
    const layers = region?.layers || [];
    const selectedImage = layers.find(layer => layer.id === images.value);
    const image = selectedImage?.availability === "present" ? selectedImage : null;
    const overlay = layers.find(layer => layer.id === overlays.value);
    const roi = layers.find(layer => layer.id === rois.value);
    const solo = overlay?.sequence && independent.checked;
    const driver = solo ? overlay : selectedImage ? image : overlay;
    get("independent-control").hidden = !image || !overlay?.sequence;
    const requestedFrame = nav.choose(driver, Boolean(solo), frameMap(overlay, image));
    const resume = driver && position?.driverId === driver.id;
    const frame = resume ? Math.min(position.frame, driver.frames - 1) : requestedFrame;
    nav.pending();
    const drawn = [];
    const active = new Map();
    const issues = notice ? [notice] : [], notes = [];
    let label;

    try {
      if (selectedImage && !image && !solo) {
        throw new Error(selectedImage.name + " — " + selectedImage.availability);
      }
      if (driver && driver.availability !== "present") {
        throw new Error(driver.name + " — " + driver.availability);
      }
      if (driver) {
        const item = await draw(render, driver, frame);
        if (!render.current()) return;
        drawn.push(item);
        active.set(driver === image ? "image" : "overlay", item);
      }
      for (const layer of [!solo && image && roi !== overlay ? roi : null, overlay]) {
        if (!layer) continue;
        if (layer === driver) {
          if (layer.role === "labels") label = drawn[0];
          continue;
        }
        if (layer.availability !== "present") {
          issues.push(layer.name + " — " + layer.availability);
          continue;
        }
        const mapping = frameMap(layer, image);
        if (mapping && mapping[frame] === null) {
          if (!notes.length) notes.push("No overlay for this frame.");
          continue;
        }
        if (!mapping && (layer.sequence || layer.frame_map)) {
          issues.push("No declared frame correspondence. Inspect this layer independently.");
          continue;
        }
        try {
          const item = await draw(render, layer, frame, image);
          if (!render.current()) return;
          drawn.push(item);
          active.set(layer === overlay ? "overlay" : "roi", item);
          if (layer.role === "labels") label = item;
        } catch (error) {
          if (!render.current()) return;
          if (error.code === "source_unavailable") {
            // A paired request can discover source invalidation after the image request succeeded.
            drawn.length = 0;
            active.clear();
            label = null;
            throw new Error(image.name + " — " + error.message);
          }
          issues.push(layer.name + " — " + error.message);
        }
      }
    } catch (error) {
      if (!render.current()) return;
      const prior = lastView;
      if (rollbackImage && selectedImage && !drawn.length && prior?.region === region?.id
          && prior.imageId && prior.imageId !== selectedImage.id) {
        const previousPosition = currentPosition();
        images.value = prior.imageId;
        overlays.value = prior.overlayId;
        independent.checked = prior.independent;
        roiOff = prior.roiOff;
        chooseRois();
        chooseCompare();
        if (Array.from(compares.options).some(option => option.value === prior.compareId)) {
          compares.value = prior.compareId;
        }
        rois.value = prior.roiId;
        // Revalidate the previous image and its layers before restoring them.
        return renderVolumes({fresh: true, position: previousPosition, notice: error.message});
      }
      issues.push(error.message);
    } finally {
      if (render.current()) setViewerLoading(false);
    }

    positionNotice = "";
    displayVolumes(render, drawn, active, resume ? position.world : null);
    showRenderNotices([...issues, positionNotice].filter(Boolean), notes);
    if ((driver || selectedImage) && !drawn.length) nav.failed();
    else nav.display(frame);
    curves.show(driver, (drawn.length ? [driver, overlay !== driver && frameMap(overlay, image) && overlay] : [])
      .filter(layer => layer?.sequence && (layer.role === "image" || layer.role === "map"))
      .map(layer => ({id: layer.id, name: layer.name, frames: layer.frames,
        volume: Array.from(active.values()).find(item => item.id === layer.id)?.volume,
        mapping: layer === driver ? null : frameMap(layer, image),
        url: layerUrl(layer) + "/curve?revision=" + layer.revision})));
    const source = image && overlay !== driver ? {id: image.id, frame, revision: image.revision} : null;
    if (label) picker.setLayer({viewer: nv, volume: label.volume, url: layerUrl(overlay) + "/zone",
      bindings: overlay.bindings, modalities: overlay.measurement_modalities, source});
    lastView = drawn.length ? {region: region?.id, imageId: active.has("image") ? image.id : "",
      overlayId: overlays.value, roiId: rois.value, roiOff, driver, frame, independent: independent.checked,
      compareId: compares.value} : null;
    showCompare(active.has("image") ? image : null);
  }

  function chooseRois() {
    const image = region?.layers.find(layer => layer.id === images.value && layer.availability === "present");
    const choices = image ? region.layers.filter(layer => layer.role === "mask" &&
      !layer.sequence && !layer.frame_map && (layer.availability === "present" || layer.id === rois.value) &&
      (layer.sources.includes(image.id) || (!image.sequence && !layer.sources.length))) : [];
    options(rois, choices, "None");
    if (!roiOff && !rois.value) rois.value = choices.find(layer => layer.availability === "present")?.id || "";
    get("results-roi-control").hidden = !choices.length;
  }

  function chooseRegion(defaultImage = true) {
    region = results.regions.find(item => item.id === regions.value);
    const layers = region?.layers || [];
    const sources = layers.filter(layer => layer.role === "image");
    options(images, sources, "None");
    options(overlays, layers.filter(layer => ["labels", "mask", "map"].includes(layer.role)), "None");
    if (defaultImage && !images.value) images.value = (sources.find(layer => layer.modality === "T1" && layer.availability === "present")
      || sources.find(layer => layer.availability === "present"))?.id || "";
    const externals = sources.filter(layer => layer.reconnectable);
    const reconnect = get("reconnect-image");
    options(reconnect, externals, "Choose an image");
    if (!reconnect.value && externals.length === 1) reconnect.value = externals[0].id;
    get("results-reconnect").hidden = externals.length === 0;
    if (defaultImage) roiOff = false;
    chooseRois();
    chooseCompare();
    listFiles();
  }

  async function update(change) {
    const controls = [regions, images, overlays, rois, compares, independent, refresh, get("frame-index")];
    const restoreFocus = keepFocus();
    for (const control of controls) control.disabled = true;
    picker.setLayer(null);
    clearReport();
    showRenderNotices();
    get("reconnect-status").textContent = "";
    const position = currentPosition();
    try {
      if (change !== "region") {
        // Cancel prior render work and stop sampling files while their integrity is being checked.
        const revalidation = renderer.next();
        nav.choose(null);
        nav.pending();
        displayVolumes(revalidation, [], new Map());
        compare.hide();
        curves.forget();
        lastView = null;
        setViewerLoading(true);
        const prior = regions.value;
        const options = change === "refresh" ? {method: "POST"} : undefined;
        listing = true;
        try {
          await readInventory(options);
        } finally {
          listing = false;
        }
        if (!revalidation.current()) return;
        const run = results.run;
        const runTitle = get("results-run");
        runTitle.textContent = runTitle.title = [run.id, run.producer + " " + run.producer_version,
          run.protocol.id + " " + run.protocol.version].join(" · ");
        regions.replaceChildren(...results.regions.map(item => new Option(item.key.join(" / "), item.id)));
        if (results.regions.some(item => item.id === prior)) regions.value = prior;
      }
      if (change !== "refresh") independent.checked = false;
      chooseRegion(!region || change !== "refresh");
      await renderVolumes({position: change === "refresh" ? position : null});
    } catch (error) {
      setViewerNotice(message, error.message, "error");
      setViewerLoading(false);
    } finally {
      for (const control of controls) control.disabled = false;
      restoreFocus();
    }
  }

  regions.addEventListener("change", () => update("region"));
  images.addEventListener("change", () => {
    independent.checked = false;
    roiOff = false;
    chooseRois();
    chooseCompare();
    renderVolumes({rollbackImage: true});
  });
  compares.addEventListener("change", () => {
    if (lastView) lastView.compareId = compares.value;
    showCompare(displayed.get("image"));
  });
  overlays.addEventListener("change", () => {
    independent.checked = false;
    renderVolumes();
  });
  rois.addEventListener("change", () => {
    roiOff = !rois.value;
    renderVolumes();
  });
  independent.addEventListener("change", () => renderVolumes());
  refresh.addEventListener("click", () => update("refresh"));
  layerStyles.addEventListener("pointerdown", event => {
    if (event.target.matches("[data-opacity]")) redrawStyles.beginDrag(event);
  });
  layerStyles.addEventListener("input", event => {
    if (!event.target.matches("[data-visible], [data-opacity]")) return;
    const key = event.target.closest("[data-results-layer]")?.dataset.resultsLayer;
    if (key && displayed.has(key)) {
      applyOpacity(styles.get(key), displayed.get(key));
      redrawStyles.schedule(event.target.matches("[data-visible]"));
      showColorBar();
      showOutlines();
    }
  });
  get("reconnect-submit").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    const lid = get("reconnect-image").value;
    const path = get("reconnect-path").value.trim();
    const status = get("reconnect-status");
    const rid = region?.id;
    if (!lid || !path) {
      status.textContent = "Choose an image and enter its absolute file path.";
      return;
    }
    const restoreFocus = keepFocus();
    button.disabled = true;
    status.textContent = "Verifying source…";
    try {
      await request("/api/results/" + rid + "/layer/" + lid + "/reconnect", {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({path}),
      });
      await readInventory();
      if (region?.id !== rid) {
        region = results.regions.find(item => item.id === regions.value);
        return;
      }
      status.textContent = "Source verified and reconnected.";
      // A refresh that is waiting for its own file list will list and draw these files.
      if (listing) return;
      chooseRegion(false);
      if (images.value === lid) await renderVolumes();
    } catch (error) {
      if (region?.id === rid) status.textContent = error.message;
    } finally {
      button.disabled = false;
      restoreFocus();
    }
  });
  try {
    await nv.attachToCanvas(canvas);
    setPaneReference = bindWorkspaceControls(nv, {beside: () => compare?.partner(nv)});
    compare = createCompareView({viewer: nv, options: viewerOptions, onValue: readout.setBeside, onTone() {}});
    capFadeOpacity(nv);
    outlines = createOutlines(nv);
    colorBar = createColorBar(nv);
    createPictureSaver({viewer: nv, compare, colorBar});
    createShortcuts({viewer: nv, compare});
    nv.onLocationChange = location => {
      readout.show(location);
      colorBar.locate(location);
      compare.locate(location);
      curves.locate();
    };
    // The right mouse button and a double-click set the first layer's contrast.
    nv.onIntensityChange = volume => {
      const style = Array.from(styles.values()).find(style => style.tone.volume === volume);
      style?.tone.adopt(volume.cal_min, volume.cal_max);
    };
    await update("initial");
  } catch (error) {
    setViewerNotice(message, error.message, "error");
  } finally {
    setViewerLoading(false);
  }
})();
