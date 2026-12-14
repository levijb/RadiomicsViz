"use strict";

(async function () {
  const get = id => document.getElementById(id);
  const canvas = get("gl");
  const picker = createZoneSelection(canvas);
  const regions = get("results-region"), images = get("results-image"), overlays = get("results-overlay");
  const rois = get("results-roi"), independent = get("independent-overlay");
  const refresh = get("results-rescan"), message = get("results-message");
  const report = get("results-report");
  const layerStyles = get("results-layer-styles");
  const reports = new Set(["recorded_qc", "summary", "provenance"]);
  const blind = document.body.dataset.blind === "true";
  let results, region;
  const names = new Map();
  const styles = new Map(Array.from(layerStyles.querySelectorAll("[data-results-layer]"), fieldset => [
    fieldset.dataset.resultsLayer, {
      fieldset, visible: fieldset.querySelector("[data-visible]"),
      opacity: fieldset.querySelector("[data-opacity]"), color: fieldset.querySelector("[data-color]"),
      output: fieldset.querySelector("output"),
    },
  ]));
  let displayed = new Map();
  const nv = new niivue.Niivue({
    isNearestInterpolation: true, isForceMouseClickToVoxelCenters: true, isSliceMM: true,
    isColorbar: false, crosshairWidth: 0.5, crosshairWidthUnit: "percent",
    backColor: [0, 0, 0, 1], crosshairColor: [1, 0.35, 0.35, 0.85], show3Dcrosshair: true,
  });
  const renderer = createFrameRenderer(nv, names, get("readout"));
  const nav = createFrameNavigation(nv, () => renderVolumes(), true);

  function applyLayerStyle(key, item) {
    const style = styles.get(key);
    style.fieldset.hidden = !item;
    style.output.value = Number(style.opacity.value).toFixed(2);
    if (!item) return;
    // Keep hidden volumes on the same physical grid and frame as visible volumes.
    const opacity = style.visible.checked ? Number(style.opacity.value) : 0;
    const config = colorChoices(nv, item, key === "roi" ? 1 : 0);
    const selected = config.choices.some(choice => choice.id === style.selected) ? style.selected : config.fallback;
    const apply = value => {
      const color = applyColor(item, config, value);
      if (key === "overlay" && color) labelLegend(get("results-legend"), item, color, item.recorded);
    };
    if (style.item !== item) {
      style.item = item;
      colorMenu(style.color, item.name, config, selected, value => {
        style.selected = value;
        apply(value);
        nv.updateGLVolume();
      });
    }
    apply(selected);
    if (item.volume.opacity !== opacity) item.volume.opacity = opacity;
  }

  async function request(url, options) {
    const response = await viewerFetch(url, options);
    if (!response.ok) throw new Error((await response.json()).message || "Could not read the artifact.");
    return response;
  }

  function options(select, layers, placeholder) {
    const previous = select.value;
    select.replaceChildren(new Option(placeholder, ""), ...layers.map(layer => {
      const extra = layer.availability === "present" ? "" : " (" + layer.availability + ")";
      return new Option(layer.name + extra, layer.id);
    }));
    if (layers.some(layer => layer.id === previous)) select.value = previous;
  }

  function listFiles() {
    const table = get("results-files").tBodies[0];
    table.replaceChildren();
    report.hidden = true;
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
            report.hidden = false;
            report.textContent = "";
            report.scrollIntoView({block: "nearest"});
            try {
              const data = await (await request("/api/results/report/" + scope + "/" + file.id)).json();
              if (!report.hidden) report.textContent = data.text;
            } catch (error) {
              if (!report.hidden) report.textContent = error.message;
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
    report.textContent = "";
    report.hidden = true;
  });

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

  async function renderVolumes() {
    const render = renderer.next();
    picker.setLayer(null);
    get("results-legend").textContent = "";
    message.textContent = "";
    const layers = region?.layers || [];
    const selectedImage = layers.find(layer => layer.id === images.value);
    const image = selectedImage?.availability === "present" ? selectedImage : null;
    const overlay = layers.find(layer => layer.id === overlays.value);
    const roi = layers.find(layer => layer.id === rois.value);
    const solo = overlay?.sequence && independent.checked;
    const driver = solo ? overlay : image || overlay;
    get("independent-control").hidden = !image || !overlay?.sequence;
    if (selectedImage && !image) message.textContent = selectedImage.name + " — " + selectedImage.availability;
    const frame = nav.choose(driver);
    nav.pending();
    const drawn = [];
    const active = new Map();
    let label;
    try {
      if (driver && driver.availability !== "present") {
        throw new Error(driver.name + " — " + driver.availability);
      }
      if (driver) {
        const item = await draw(render, driver, frame);
        drawn.push(item);
        active.set(driver === image ? "image" : "overlay", item);
      }
      if (!render.current()) return;
      for (const layer of [!solo && image && roi !== overlay ? roi : null, overlay]) {
        if (!layer) continue;
        if (layer === driver) {
          if (layer.role === "labels") label = drawn[0];
          continue;
        }
        if (layer.availability !== "present") {
          message.textContent = layer.name + " — " + layer.availability;
          continue;
        }
        const mapping = layer.frame_map?.source === image.id ? layer.frame_map.overlay_frame_by_source_frame : null;
        if (mapping && mapping[frame] === null) {
          message.textContent = "No overlay for this frame.";
          continue;
        }
        if (!mapping && (layer.sequence || layer.frame_map)) {
          message.textContent = "No declared frame correspondence. Inspect this layer independently.";
          continue;
        }
        const item = await draw(render, layer, frame, image);
        if (!render.current()) return;
        drawn.push(item);
        active.set(layer === overlay ? "overlay" : "roi", item);
        if (layer.role === "labels") label = item;
      }
    } catch (error) {
      if (!render.current()) return;
      message.textContent = error.message;
    }
    if (!render.current()) return;
    displayed = active;
    for (const key of styles.keys()) applyLayerStyle(key, displayed.get(key));
    if (!render.commit(drawn)) return;
    if (driver && !drawn.length) nav.failed();
    else nav.display(frame);
    if (!label) return;
    const volume = label.volume;
    const source = image && overlay !== driver ? {id: image.id, frame, revision: image.revision} : null;
    picker.setLayer({viewer: nv, volume, url: layerUrl(overlay) + "/zone", bindings: overlay.bindings,
      modalities: overlay.measurement_modalities, source});
  }

  function chooseRois(defaultRoi) {
    const image = region?.layers.find(layer => layer.id === images.value);
    const choices = image ? region.layers.filter(layer => layer.role === "mask" &&
      !layer.sequence && !layer.frame_map && layer.availability === "present" &&
      (layer.sources.includes(image.id) || (!image.sequence && !layer.sources.length))) : [];
    options(rois, choices, "None");
    if (defaultRoi && !rois.value && choices.length) rois.value = choices[0].id;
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
    chooseRois(true);
    listFiles();
  }

  async function update(change) {
    for (const control of [regions, images, overlays, refresh]) control.disabled = true;
    picker.setLayer(null);
    message.textContent = "";
    get("reconnect-status").textContent = "";
    try {
      if (change === "refresh") {
        const prior = regions.value;
        results = await (await request("/api/results")).json();
        const run = results.run;
        get("results-run").textContent = [run.id, run.producer + " " + run.producer_version,
          run.protocol.id + " " + run.protocol.version].join(" · ");
        regions.replaceChildren(...results.regions.map(item => new Option(item.key.join(" / "), item.id)));
        if (results.regions.some(item => item.id === prior)) regions.value = prior;
      }
      independent.checked = false;
      chooseRegion();
      await renderVolumes();
    } catch (error) {
      message.textContent = error.message;
    } finally {
      for (const control of [regions, images, overlays, refresh]) control.disabled = false;
    }
  }

  regions.addEventListener("change", () => update("region"));
  images.addEventListener("change", () => {
    independent.checked = false;
    chooseRois(true);
    renderVolumes();
  });
  overlays.addEventListener("change", () => {
    independent.checked = false;
    renderVolumes();
  });
  rois.addEventListener("change", () => renderVolumes());
  independent.addEventListener("change", () => renderVolumes());
  refresh.addEventListener("click", () => update("refresh"));
  layerStyles.addEventListener("input", event => {
    const key = event.target.closest("[data-results-layer]")?.dataset.resultsLayer;
    if (key && displayed.has(key)) {
      applyLayerStyle(key, displayed.get(key));
      nv.updateGLVolume();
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
    button.disabled = true;
    status.textContent = "Verifying source…";
    try {
      await request("/api/results/" + rid + "/layer/" + lid + "/reconnect", {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({path}),
      });
      const data = await (await request("/api/results")).json();
      if (region?.id !== rid) return;
      results = data;
      chooseRegion(false);
      status.textContent = "Source verified and reconnected.";
      if (images.value === lid) await renderVolumes();
    } catch (error) {
      if (region?.id === rid) status.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
  try {
    await nv.attachToCanvas(canvas);
    bindWorkspaceControls(nv);
    nv.onLocationChange = location => {
      const mm = Array.from(location.mm).slice(0, 3).map(value => Number(value.toFixed(3)));
      const readout = get("readout");
      readout.textContent = ["World (RAS mm) " + mm.join(", "), ...location.values
        .filter(sample => names.has(sample.id)).map(sample => names.get(sample.id) + ": " + sample.value)].join(" · ");
      readout.title = readout.textContent;
    };
    await update("refresh");
  } catch (error) {
    message.textContent = error.message;
  }
})();
