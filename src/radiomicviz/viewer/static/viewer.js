/* RadiomicsViz read-only viewer. Every user-controlled string is rendered with textContent. */
"use strict";
(function () {
  const BLIND = document.body.dataset.blind === "true";
  const STAGES = ["whole", "voxelwise", "habitats", "habitat_features"];
  const STAGE_LABEL = { whole: "whole", voxelwise: "voxelwise", habitats: "habitats", habitat_features: "habitat-features" };
  const STATUSES = ["complete", "complete_with_failures", "skipped", "failed", "blocked", "not recorded"];
  const HABITAT_METHODS = ["fixed_k2", "adaptive_k1to3", "geometric_1mm"];
  const MAP_COLORMAPS = ["viridis", "plasma", "inferno", "hot", "warm", "cool", "gray"];
  const LABEL_COLORS = [[230, 75, 53], [77, 187, 213], [0, 160, 135], [243, 155, 18]];
  const MOST_LABELS = 32;
  const LAYER_ROLES = ["background", "mask", "habitat", "feature"]; // From the bottom of the picture to the top.
  const state = {
    project: null, regions: [], total: 0, rid: null, detail: null, nv: null,
    volumes: { background: null, mask: null, habitat: null, feature: null },
    // What the user picked, by name, so the next region shows the same if it has it.
    chosen: { background: null, habitat: "", mapModality: null, feature: null },
    featureLayers: [], lockedRange: null, statsCache: {}, readoutNames: {},
    // The crosshair's position (RAS mm), and the volume whose grid it was last placed on.
    world: null, grid: null,
    wholeData: null, habitatData: null, qcRows: 0, chart: null,
  };
  // One ticket sequence for each part of the page that a late response could overwrite.
  const requests = Object.fromEntries(["regions", "region", "background", "mask", "habitat", "feature", "whole", "habitatTable",
    "verify", "qc", "downloads", "distribution", "cohort", "featureNames", "summary"].map((name) => [name, latestRequest()]));
  const zoneSelection = createZoneSelection(document.getElementById("gl"));

  // ------------------------------------------------------------------ helpers
  function $(id) { return document.getElementById(id); }
  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
      else if (value !== undefined && value !== null) node.setAttribute(key, String(value));
    }
    for (const child of children) {
      if (child === null || child === undefined) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); return node; }
  function option(value, label, selected) {
    const node = el("option", { value: value, text: label === undefined ? value : label });
    if (selected) node.selected = true;
    return node;
  }
  // Give a list new names and keep the chosen one if it is still there.
  function fillOptions(id, names) {
    const select = $(id), kept = select.value;
    clear(select);
    for (const name of names) select.append(option(name, name, name === kept));
  }
  const SHORT_STATUS = { complete: "c", complete_with_failures: "c!", skipped: "s", failed: "f", blocked: "b", "not recorded": "–" };
  function statusChip(status, reason, stage) {
    const title = [stage && STAGE_LABEL[stage], stage && status, reason].filter(Boolean).join(": ");
    return el("span", { class: "status status-" + status.replace(/[^a-z]+/g, "-"), title, text: stage ? SHORT_STATUS[status] || status : status });
  }
  function fmt(value) {
    if (value === null || value === undefined || value === "") return "";
    if (typeof value === "number") {
      if (!isFinite(value)) return String(value);
      const magnitude = Math.abs(value);
      return magnitude !== 0 && (magnitude < 1e-3 || magnitude >= 1e6) ? value.toExponential(4) : String(Number(value.toPrecision(6)));
    }
    return String(value);
  }
  class ApiError extends Error { constructor(message, code) { super(message); this.code = code; } }
  async function request(path, options) {
    const response = await fetch(path, Object.assign({ credentials: "same-origin" }, options || {}));
    if (response.ok) return response;
    let body = null;
    try { body = await response.json(); } catch (error) { /* The status is all there is to say. */ }
    throw new ApiError(body && body.message ? body.message : "request failed (" + response.status + ")", body && body.error);
  }
  async function api(path, options) {
    const response = await request(path, Object.assign({ headers: { Accept: "application/json" } }, options || {}));
    try { return await response.json(); } catch (error) { throw new ApiError("incomplete response from the viewer server", "incomplete"); }
  }
  function showError(container, error) {
    clear(container).append(el("p", { class: "fail-text", text: "Could not load: " + error.message }));
  }
  // Each layer has its own messages, so showing it again replaces what was said about it and nothing else.
  const messages = Object.fromEntries(["region", ...LAYER_ROLES, "range"].map((about) => [about, el("div")]));
  $("layer-warnings").append(...Object.values(messages));
  function say(about, kind, text) { messages[about].append(el("p", { class: kind + "-text", text: text })); }
  function counted(number, noun) { return number + " " + noun + (number === 1 ? "" : "s"); }
  function regionName(row) { return row.subject + " / " + row.session + " / " + row.region; }
  function safeFileName(text) { return String(text).replace(/[^A-Za-z0-9._-]+/g, "_").slice(0, 120); }

  // ------------------------------------------------------------------ tabs
  for (const button of document.querySelectorAll(".tabs button")) {
    button.addEventListener("click", () => selectTab(button.dataset.tab));
  }
  function selectTab(name) {
    for (const button of document.querySelectorAll(".tabs button")) {
      button.classList.toggle("active", button.dataset.tab === name);
      button.setAttribute("aria-selected", String(button.dataset.tab === name));
    }
    for (const tab of document.querySelectorAll(".tab")) tab.classList.toggle("active", tab.id === "tab-" + name);
    if (name === "qc") loadQc();
    if (name === "cohort") {
      loadCohortRegions();
      // The chart marks the selected region.
      if (state.chart && state.chart.rid !== state.rid) loadDistribution(state.chart.query);
    }
    if (name === "regions") {
      if (state.pendingRid) { const rid = state.pendingRid; state.pendingRid = null; openRegion(rid, true); }
      else if (state.nv) { if (state.nv.resizeListener) state.nv.resizeListener(); state.nv.drawScene(); }
    }
  }
  function regionsVisible() { return $("tab-regions").classList.contains("active"); }
  for (const button of document.querySelectorAll(".subtabs button")) {
    button.addEventListener("click", () => {
      for (const other of document.querySelectorAll(".subtabs button")) {
        other.classList.toggle("active", other === button);
        other.setAttribute("aria-pressed", String(other === button));
      }
      for (const panel of document.querySelectorAll(".subtab")) panel.classList.toggle("active", panel.id === "sub-" + button.dataset.sub);
    });
  }

  // ------------------------------------------------------------------ overview
  async function loadProject() {
    state.project = await api("/api/project");
    const project = state.project;
    $("project-line").textContent = "Variant " + project.variant +
      ", " + counted(project.counts.regions, "region");
    const table = clear($("project-table"));
    const rows = [
      ["Subjects", project.counts.subjects], ["Sessions", project.counts.sessions],
      ["Regions", project.counts.regions], ["Region types", project.counts.region_types.join(", ")],
      ["Modalities", project.counts.modalities.join(", ")],
      ["Variant", project.variant],
      ["Manifest input status", project.manifest.reference_status || "unknown"],
      ["Output folder", project.roots.output_root], ["Data folder", project.roots.data_root],
    ];
    for (const [label, value] of rows) table.append(el("tr", null, el("td", { text: label }), el("td", { text: value })));
    renderBanners();
  }
  function renderBanners() {
    const project = state.project;
    const box = clear($("banners"));
    const nonReference = [];
    for (const [stage, info] of Object.entries(project.stages)) {
      if (info.ran && info.reference_compatible === false) nonReference.push(STAGE_LABEL[stage] + ": " + (info.reference_deviations || []).join("; "));
    }
    if (project.manifest.reference_status && project.manifest.reference_status !== "reference-compatible") {
      nonReference.push("manifest: " + project.manifest.reference_status);
    }
    if (nonReference.length) {
      box.append(el("div", { class: "banner fail" }, el("strong", { text: "Non-reference run. " }),
        "Results were explicitly allowed to differ from the protocol: " + nonReference.join(" | ")));
    }
    const missing = Object.entries(project.stages).filter(([, info]) => !info.ran).map(([stage]) => STAGE_LABEL[stage]);
    if (missing.length) box.append(el("div", { class: "banner info", text: "Partial outputs: no run metadata yet for " + missing.join(", ") + "." }));
    const staging = Object.entries(project.stages).filter(([, info]) => info.staging_present).map(([stage]) => STAGE_LABEL[stage]);
    if (staging.length) box.append(el("div", { class: "banner warn", text: "A run may be in progress (staging folders present): " + staging.join(", ") + ". Rescan when it finishes." }));
    if (project.changed_since_scan) box.append(el("div", { class: "banner warn", text: "Outputs changed since the last scan. Use Rescan." }));
    if (BLIND) box.append(el("div", { class: "banner info", text: "Blind mode: identifiers are replaced by pseudonyms and downloads are disabled." }));
  }
  async function loadStatus() {
    const data = await api("/api/status");
    const counts = clear($("stage-counts"));
    counts.append(el("tr", null, el("th", { text: "Stage" }), ...STATUSES.map((status) => el("th", { text: status }))));
    for (const stage of STAGES) {
      counts.append(el("tr", null, el("td", { text: STAGE_LABEL[stage] }), ...STATUSES.map((status) => el("td", { text: data.counts[stage][status] || "" }))));
    }
    const matrix = clear($("status-matrix"));
    matrix.append(el("tr", null, el("th", { text: "Region" }), el("th", { text: "Type" }), el("th", { text: "Voxels" }),
      ...STAGES.map((stage) => el("th", { text: STAGE_LABEL[stage] }))));
    const rows = data.regions.slice(0, 2000);
    $("matrix-note").textContent = rows.length < data.regions.length
      ? "The first " + rows.length + " of " + data.regions.length + " regions. The Regions tab lists them all." : "";
    for (const row of rows) {
      const link = el("a", { href: "#", text: regionName(row), onclick: (event) => { event.preventDefault(); openRegion(row.rid); } });
      matrix.append(el("tr", null, el("td", null, link), el("td", { text: row.region_type }), el("td", { text: row.voxels === null ? "" : row.voxels }),
        ...STAGES.map((stage) => el("td", null, statusChip(row.stages[stage].status, row.stages[stage].reason)))));
    }
    fillFilters(data.regions);
    return data.regions;
  }
  function fillFilters(rows) {
    const subjects = [...new Set(rows.map((row) => row.subject))].sort();
    const sessions = [...new Set(rows.map((row) => row.session))].sort();
    const types = [...new Set(rows.map((row) => row.region_type))].sort();
    for (const [id, values] of [["f-subject", subjects], ["f-session", sessions], ["f-type", types]]) {
      const select = $(id);
      const current = select.value;
      clear(select).append(option("", "all"));
      for (const value of values) select.append(option(value, value, value === current));
    }
    const stage = $("f-stage");
    if (stage.options.length === 1) {
      for (const name of STAGES) stage.append(option(name, STAGE_LABEL[name]));
      for (const name of STATUSES) $("f-status").append(option(name));
    }
  }
  $("rescan").addEventListener("click", async () => {
    try {
      await api("/api/rescan", { method: "POST" });
      await loadProject();
      const regions = await loadStatus();
      if (state.rid && !regions.some((row) => row.rid === state.rid)) {
        closeRegion(new ApiError("the region is no longer in the manifest", "unknown_region"));
      }
      await loadRegions(true);
      loadCohortControls();
      // Opening one of these tabs reads its tables, so only the open one is out of date.
      if ($("tab-qc").classList.contains("active")) loadQc();
      if ($("tab-cohort").classList.contains("active")) loadCohortRegions();
      if (state.chart) loadDistribution(state.chart.query);
      if (state.rid) await openRegion(state.rid, true);
    } catch (error) { showError($("banners"), error); }
  });

  // ------------------------------------------------------------------ region list
  function filterQuery(offset) {
    const params = new URLSearchParams();
    const pairs = [["q", "f-q"], ["subject", "f-subject"], ["session", "f-session"], ["region_type", "f-type"],
      ["stage", "f-stage"], ["status", "f-status"], ["min_voxels", "f-min"], ["max_voxels", "f-max"], ["sort", "f-sort"]];
    for (const [name, id] of pairs) if ($(id).value) params.set(name, $(id).value);
    params.set("offset", offset); params.set("limit", 200);
    return "/api/regions?" + params.toString();
  }
  async function loadRegions(reset) {
    const current = requests.regions();
    const more = $("more-regions"), focused = document.activeElement === more;
    // "Show more" continues the listed rows, so it must wait for a new list to arrive.
    more.disabled = true;
    try {
      const data = await api(filterQuery(reset ? 0 : state.regions.length));
      if (!current()) return;
      state.total = data.total;
      state.regions = reset ? data.regions : state.regions.concat(data.regions);
      renderRegions();
      $("region-count").textContent = counted(state.total, "region") + (state.total === 1 ? " matches" : " match");
    } catch (error) {
      if (!current()) return;
      if (reset) { state.total = 0; state.regions = []; renderRegions(); }
      $("region-count").textContent = "Could not load: " + error.message;
    }
    more.disabled = false;
    if (focused) more.focus(); // Disabling the button dropped the keyboard focus.
  }
  function renderRegions() {
    const list = clear($("region-items"));
    for (const row of state.regions) {
      const dots = el("span", { class: "dots" }, ...STAGES.map((stage) => statusChip(row.stages[stage].status, row.stages[stage].reason, stage)));
      const item = el("li", { "data-rid": row.rid, tabindex: "0" }, el("span", { text: regionName(row) }), dots,
        el("div", { class: "muted", text: row.region_type + (row.voxels === null ? "" : ", " + row.voxels + " voxels") }));
      item.addEventListener("click", () => openRegion(row.rid));
      list.append(item);
    }
    markSelected(false);
    $("more-regions").hidden = state.regions.length >= state.total;
  }
  function markSelected(reveal) {
    const list = $("region-items");
    for (const item of list.children) {
      const selected = item.dataset.rid === state.rid;
      item.classList.toggle("selected", selected);
      if (!selected) { item.removeAttribute("aria-current"); continue; }
      item.setAttribute("aria-current", "true");
      if (!reveal) continue;
      // The j and k keys can move past the visible rows. Scroll only the list, not the page.
      const frame = list.getBoundingClientRect(), row = item.getBoundingClientRect();
      if (row.top < frame.top) list.scrollTop += row.top - frame.top;
      else if (row.bottom > frame.bottom) list.scrollTop += row.bottom - frame.bottom;
    }
  }
  $("region-items").addEventListener("keydown", (event) => {
    const item = event.target.closest("li");
    if (!item || (event.key !== "Enter" && event.key !== " ")) return;
    event.preventDefault();
    openRegion(item.dataset.rid);
  });
  for (const id of ["f-subject", "f-session", "f-type", "f-stage", "f-status", "f-sort"]) $(id).addEventListener("change", () => loadRegions(true));
  for (const id of ["f-q", "f-min", "f-max"]) $(id).addEventListener("input", debounce(() => loadRegions(true), 250));
  $("more-regions").addEventListener("click", () => loadRegions(false));
  function debounce(fn, ms) { let timer = null; return (...args) => { clearTimeout(timer); timer = setTimeout(() => fn(...args), ms); }; }

  // ------------------------------------------------------------------ NiiVue
  function ensureViewer() {
    if (state.nv) return state.nv;
    if (!window.niivue || !window.niivue.Niivue) throw new Error("the bundled NiiVue library did not load");
    const nv = createNiivue({
      backColor: [0, 0, 0, 1], show3Dcrosshair: true, isOrientationTextVisible: true,
      isNearestInterpolation: true, isForceMouseClickToVoxelCenters: true,
      crosshairColor: [1, 0.85, 0, 1], crosshairWidth: 0.5, isColorbar: true,
    });
    nv.attachToCanvas($("gl"));
    nv.setInterpolation(true);
    nv.onLocationChange = (location) => renderReadout(location);
    state.nv = nv;
    applyLayout();
    return nv;
  }
  // The first layer creates the viewer, and by then a layout may have been chosen.
  function applyLayout() {
    const nv = state.nv;
    if (!nv) return;
    const types = { multiplanar: nv.sliceTypeMultiplanar, axial: nv.sliceTypeAxial, coronal: nv.sliceTypeCoronal, sagittal: nv.sliceTypeSagittal, render: nv.sliceTypeRender };
    nv.setSliceType(types[$("c-slice").value]);
    nv.setRadiologicalConvention($("c-radiological").checked);
  }
  // Layer IDs belong to the displayed region. state.rid already names the next one while it loads.
  function layerUrl(layer) { return "/api/region/" + state.detail.rid + "/layer/" + layer.id; }
  function layerKey(layer) { return state.detail.rid + ":" + layer.id; }
  async function layerStats(layer) {
    const key = layerKey(layer), cache = state.statsCache;
    if (!cache[key]) cache[key] = await api(layerUrl(layer) + "/display");
    return cache[key];
  }
  function layerName(role, layer) {
    return role === "feature" ? layer.feature : role === "habitat" ? "habitat " + layer.method
      : role === "mask" ? "region mask" : "image " + layer.modality;
  }
  const whereabouts = (layer) => (layer.outside ? "outside the study's data and output folders" : "not on disk");
  const unavailable = (layer, missing) => (layer.available ? "" : layer.outside ? " (outside the study's folders)" : missing);
  function startLoad(role) {
    const detail = state.detail, latest = requests[role]();
    return () => latest() && detail === state.detail;
  }
  // Show a layer in its role, or none. The previous one stays until this one is ready. A file that cannot be shown
  // leaves only its own layer off, and says why.
  async function showLayer(role, layer, options, prepare, current = startLoad(role)) {
    const previous = state.volumes[role];
    if (layer && previous && previous.name === layer.name) return;
    try {
      if (!layer || !layer.available) {
        removeVolume(role);
        if (layer) say(role, "warn", layerName(role, layer) + ": the file is " + whereabouts(layer) + ".");
      } else {
        // Masks have no display window.
        const { stats, warnings } = role === "background" || role === "feature" ? await layerStats(layer) : { warnings: [] };
        if (!current()) return;
        const bytes = await (await request(layerUrl(layer))).arrayBuffer();
        if (!current()) return;
        const volume = await window.niivue.NVImage.loadFromUrl(Object.assign({ url: bytes, name: layer.name }, options));
        if (!current()) return;
        const nv = ensureViewer();
        removeVolume(role);
        prepare(volume, stats);
        state.volumes[role] = volume;
        state.readoutNames[volume.id] = layerName(role, layer);
        nv.addVolume(volume);
        // A layer that returns goes back below the ones drawn over it.
        const below = LAYER_ROLES.slice(0, LAYER_ROLES.indexOf(role)).filter((other) => state.volumes[other]).length;
        if (below < nv.volumes.length - 1) nv.setVolume(volume, below);
        for (const warning of warnings) say(role, "warn", layerName(role, layer) + ": " + warning);
        if (stats && stats.all_nonfinite) say(role, "warn", layerName(role, layer) + ": no finite voxels; nothing to display.");
      }
    } catch (error) {
      if (!current()) return;
      removeVolume(role);
      say(role, "fail", layerName(role, layer) + " cannot be shown: " + error.message);
    }
    layersChanged();
  }
  function removeVolume(role) {
    const volume = state.volumes[role];
    if (volume) {
      state.nv.removeVolume(volume);
      state.volumes[role] = null;
      delete state.readoutNames[volume.id];
    }
    // These describe the layer that was shown.
    clear(messages[role]);
    if (role === "habitat") { zoneSelection.setLayer(null); clear($("habitat-legend")); }
    if (role === "feature") clear(messages.range);
  }
  function removeVolumes() {
    // Overlays first: the background sets the grid they are drawn on.
    for (const role of LAYER_ROLES.slice().reverse()) removeVolume(role);
    layersChanged();
  }
  function layersChanged() {
    const nv = state.nv, volumes = nv ? nv.volumes : [];
    // Without an image, a map is the first layer, and NiiVue would paint its missing voxels too.
    if (nv) nv.isAlphaClipDark = Boolean(volumes.length) && volumes[0] === state.volumes.feature;
    // Without a volume there is no grid, and NiiVue cannot place the crosshair.
    $("c-centroid").disabled = !volumes.length || !regionCentroid();
    if (!volumes.length) {
      state.grid = null;
      if (nv) nv.drawScene();
      clear($("readout"));
    } else if (volumes[0] !== state.grid) {
      // NiiVue keeps the crosshair as a fraction of the first volume, so another first volume would move it.
      moveCrosshair(state.world);
    } else nv.createOnLocationChange();
    updateLayerInfo();
  }
  function moveCrosshair(world) {
    const nv = state.nv;
    nv.scene.crosshairPos = (world && positionInVolume(nv.mm2frac(world, 0, true))) || [0.5, 0.5, 0.5];
    state.grid = nv.volumes[0];
    nv.drawScene();
    nv.createOnLocationChange();
  }
  // The mask recorded for the chosen image. Modalities can have different ones.
  function regionMask() {
    const layers = state.detail.layers, image = layers.find((item) => item.id === $("c-background").value);
    const masks = layers.filter((item) => item.kind === "region_mask");
    return masks.find((item) => image && item.id === image.mask) || masks[0];
  }
  function regionCentroid() {
    const mask = state.detail && regionMask();
    return mask ? mask.centroid_mm : null;
  }
  async function loadBackground() {
    const current = startLoad("background");
    const layer = state.detail.layers.find((item) => item.id === $("c-background").value);
    await showLayer("background", layer, { colormap: "gray", opacity: 1 },
      (volume, stats) => setDisplayRange(volume, stats.cal_min, stats.cal_max), current);
    // This call may have replaced one that had not loaded the overlays yet, so load them without a background too.
    for (const load of [loadMask, loadHabitat, loadFeature]) {
      if (!current()) return;
      await load();
    }
  }
  function loadMask() {
    const layer = $("c-mask").checked ? regionMask() : null;
    return showLayer("mask", layer, { colormap: "red", opacity: Number($("c-mask-opacity").value), colorbarVisible: false }, (volume) => {
      if (!keepLabel(volume, layer.label)) say("mask", "warn", "region mask: the file has no voxel with label " + layer.label + ".");
      setDisplayRange(volume, 0.5, 1);
    });
  }
  function keepLabel(volume, label) {
    // One file can hold several regions. The measurements and the centroid use only this one's label.
    if (label === null) return true;
    const { img } = volume;
    let found = false;
    for (let index = 0; index < img.length; index++) {
      if (img[index] === label) found = true;
      else img[index] = 0;
    }
    return found;
  }
  function showMapRange(volume, low, high) {
    // NiiVue draws the values at or below the start of a map's range like missing ones: not at all. Raise them a little
    // in the copy that it draws, so that they get the lowest color. The readout keeps the file's own values.
    if (!volume.measured) {
      const read = volume.getValue;
      volume.measured = volume.img;
      volume.getValue = (...voxel) => {
        const drawn = volume.img;
        volume.img = volume.measured;
        try { return read.apply(volume, voxel); } finally { volume.img = drawn; }
      };
    }
    const start = Math.fround(low), lowest = low + (high - low) / 512, hide = $("c-map-threshold").checked;
    volume.img = volume.measured.map((value) =>
      (value === start || (value < start && !hide && value !== -Infinity) ? lowest : value));
    setDisplayRange(volume, low, high);
  }
  function labelColor(value) { return LABEL_COLORS[(value - 1) % LABEL_COLORS.length]; }
  function loadHabitat() {
    const method = $("c-habitat").value;
    const kind = $("c-habitat-grid").value === "source" ? "habitat_mask_source_grid" : "habitat_mask_cropped";
    const layer = state.detail.layers.find((item) => item.kind === kind && item.method === method);
    return showLayer("habitat", layer, { colormap: "gray", opacity: Number($("c-habitat-opacity").value), colorbarVisible: false }, (volume) => {
      const zones = state.detail.habitat_index.filter((row) => row.method === method);
      zoneSelection.setLayer({
        viewer: state.nv, volume, url: layerUrl(layer) + "/zone",
        modalities: state.detail.modalities.map(value => ({id: value, name: value})),
        bindings: zones.filter(row => Number(row.mask_label_value) && row.zone_id).map(row => ({
          label: Number(row.mask_label_value), zone_id: row.zone_id, name: row.zone_name,
        })),
      });
      // A run that has not written its zone table yet still has labels to tell apart.
      const labels = new Set(zones.map((row) => Number(row.mask_label_value)).filter((value) => value > 0));
      for (const value of volume.img) if (value > 0 && value <= MOST_LABELS) labels.add(value);
      const lut = { R: [0], G: [0], B: [0], A: [0], I: [0], labels: [""] };
      const legend = $("habitat-legend");
      for (const value of [...labels].sort((a, b) => a - b)) {
        const [red, green, blue] = labelColor(value);
        const zone = zones.find((row) => Number(row.mask_label_value) === value);
        lut.R.push(red); lut.G.push(green); lut.B.push(blue); lut.A.push(255); lut.I.push(value);
        lut.labels[value] = zone ? zone.zone_name : "label " + value;
        const swatch = el("i");
        swatch.style.background = "rgb(" + labelColor(value).join(",") + ")";
        legend.append(el("span", null, swatch, lut.labels[value]));
      }
      legend.append(el("div", { class: "muted", text: state.detail.label_order_note }));
      volume.setColormapLabel(lut);
    });
  }
  function selectedFeature() { return state.featureLayers.find((item) => item.id === $("c-map-feature").value); }
  function loadFeature() {
    const layer = $("c-map").checked ? selectedFeature() : null;
    return showLayer("feature", layer, { colormap: $("c-map-cmap").value, opacity: Number($("c-map-opacity").value) }, (volume, stats) => {
      const locked = $("c-map-lock").checked;
      const [low, high] = (locked && state.lockedRange) || [stats.cal_min, stats.cal_max];
      if (locked) state.lockedRange = [low, high];
      $("c-map-min").value = fmt(low); $("c-map-max").value = fmt(high);
      showMapRange(volume, low, high);
    });
  }
  function renderReadout(location) {
    const box = clear($("readout"));
    if (!location) return;
    state.world = Array.from(location.mm).slice(0, 3);
    box.append(el("div", { text: "world (mm, RAS): " + state.world.map((value) => fmt(Number(value))).join(", ") }));
    for (const item of location.values || []) {
      const volume = state.nv.volumes.find(volume => volume.id === item.id);
      if (!volume || !voxelInLayer(volume, item.vox)) continue;
      const name = state.readoutNames[item.id] || item.name || "";
      box.append(el("div", { text: name + ": " + fmt(Number(item.value)) }));
    }
  }

  // ------------------------------------------------------------------ region view
  async function openRegion(rid, keepTab) {
    const current = requests.region();
    zoneSelection.setLayer(null);
    state.rid = rid;
    if (!keepTab) { state.pendingRid = null; selectTab("regions"); }
    markSelected(true);
    if (!regionsVisible()) { state.pendingRid = rid; return; }
    let detail;
    try { detail = await api("/api/region/" + rid); } catch (error) { if (current()) closeRegion(error); return; }
    if (!current()) return;
    const reopened = $("region-view").hidden, another = !state.detail || state.detail.rid !== rid;
    state.detail = detail;
    state.statsCache = {};
    removeVolumes();
    $("region-empty").hidden = true;
    $("region-view").hidden = false;
    // The canvas has no size while its panel is hidden.
    if (reopened && state.nv && state.nv.resizeListener) state.nv.resizeListener();
    $("region-title").textContent = regionName(detail) + " (" + detail.region_type + ")";
    const badges = clear($("region-badges"));
    for (const stage of STAGES) badges.append(el("span", { text: " " + STAGE_LABEL[stage] + " " }), statusChip(detail.stages[stage].status, detail.stages[stage].reason));
    if (detail.reference_statuses.some((value) => value !== "reference-compatible")) badges.append(el("span", { class: "badge-nonref", text: " non-reference" }));
    for (const box of Object.values(messages)) clear(box);
    if (detail.unsafe_identifier) say("region", "fail", "This region has an identifier that is not a plain folder name; its outputs are not read.");
    if (detail.integrity && detail.integrity.failed) {
      say("region", "fail", detail.integrity.failed + " of " + detail.integrity.checked + " files checked do not match their recorded size and SHA-256. Stages and QC lists them.");
    }
    $("grid-note").textContent = detail.grid_note;
    const chosen = state.chosen;
    const background = clear($("c-background"));
    for (const layer of detail.layers.filter((item) => item.kind === "image")) {
      background.append(option(layer.id, layer.modality + unavailable(layer, " (input not found)"), layer.modality === chosen.background));
    }
    const habitat = clear($("c-habitat"));
    habitat.append(option("", "none"));
    for (const method of [...new Set(detail.layers.filter((item) => item.kind.startsWith("habitat")).map((item) => item.method))]) habitat.append(option(method, method, method === chosen.habitat));
    const mapModality = clear($("c-map-modality")), mapped = Object.keys(detail.feature_maps).sort();
    mapModality.append(option("", "none"));
    for (const modality of mapped) mapModality.append(option(modality));
    if (chosen.mapModality !== "") mapModality.value = mapped.includes(chosen.mapModality) ? chosen.mapModality : mapped[0] || "";
    fillFeatureSelect(chosen.feature);
    fillOptions("t-whole-modality", detail.modalities);
    // Another region opens at its centroid. The same one keeps its position after a rescan.
    if (another) state.world = regionCentroid();
    // The tables follow the title at once, so none describes the previous region while the images load.
    updateLayerInfo();
    renderUnits();
    renderZones();
    loadWholeTable();
    loadHabitatTable();
    document.title = "RadiomicsViz viewer: " + (BLIND ? detail.region : regionName(detail));
    await loadBackground();
    if (!current()) return;
    await Promise.all(detail.layers.filter((layer) => layer.available).map((layer) => layerStats(layer).catch(() => null)));
    if (current()) updateLayerInfo();
  }
  function closeRegion(error) {
    // Hide the view instead of emptying it: it holds the canvas and every control the next region needs.
    requests.region(); // A response that is still on its way must not show it again.
    state.pendingRid = null;
    state.detail = null;
    state.featureLayers = [];
    // The cohort tab marks the selected region, and a rescan can have removed it.
    if (error.code === "unknown_region") state.rid = null;
    removeVolumes();
    $("region-view").hidden = true;
    showError($("region-empty"), error);
    $("region-empty").hidden = false;
  }
  function fillFeatureSelect(chosen) {
    const modality = $("c-map-modality").value;
    const query = $("c-map-search").value.toLowerCase();
    const select = clear($("c-map-feature"));
    state.featureLayers = [];
    const groups = (state.detail && state.detail.feature_maps[modality]) || {};
    for (const featureClass of Object.keys(groups).sort()) {
      const group = el("optgroup", { label: featureClass });
      for (const item of groups[featureClass]) {
        // The chosen feature stays listed when it does not match, because its map is still shown.
        if (query && !item.feature.toLowerCase().includes(query) && item.feature !== chosen) continue;
        state.featureLayers.push(Object.assign({ name: item.id + ".nii", modality: modality, kind: "feature_map", stage: "voxelwise" }, item));
        group.append(option(item.id, item.feature + unavailable(item, " (missing)"), item.feature === chosen));
      }
      if (group.children.length) select.append(group);
    }
  }
  $("c-background").addEventListener("change", () => {
    state.chosen.background = state.detail.layers.find((item) => item.id === $("c-background").value).modality;
    loadBackground();
  });
  $("c-mask").addEventListener("change", () => loadMask());
  $("c-mask-opacity").addEventListener("input", () => { const volume = state.volumes.mask; if (volume) { volume.opacity = Number($("c-mask-opacity").value); state.nv.updateGLVolume(); } });
  $("c-habitat").addEventListener("change", () => { state.chosen.habitat = $("c-habitat").value; loadHabitat(); });
  $("c-habitat-grid").addEventListener("change", () => loadHabitat());
  $("c-habitat-opacity").addEventListener("input", () => { const volume = state.volumes.habitat; if (volume) { volume.opacity = Number($("c-habitat-opacity").value); state.nv.updateGLVolume(); } });
  $("c-map").addEventListener("change", () => loadFeature());
  $("c-map-modality").addEventListener("change", () => {
    state.chosen.mapModality = $("c-map-modality").value;
    fillFeatureSelect(state.chosen.feature);
    loadFeature();
  });
  $("c-map-search").addEventListener("input", debounce(() => { const layer = selectedFeature(); fillFeatureSelect(layer && layer.feature); }, 200));
  $("c-map-feature").addEventListener("change", chooseFeature);
  function chooseFeature() { state.chosen.feature = selectedFeature().feature; loadFeature(); }
  for (const name of MAP_COLORMAPS) $("c-map-cmap").append(option(name));
  $("c-map-cmap").addEventListener("change", () => { const volume = state.volumes.feature; if (volume) { setGradient(volume, $("c-map-cmap").value); state.nv.updateGLVolume(); } });
  for (const id of ["c-map-min", "c-map-max"]) $(id).addEventListener("change", () => {
    const volume = state.volumes.feature;
    const low = $("c-map-min").valueAsNumber, high = $("c-map-max").valueAsNumber;
    clear(messages.range);
    if (!(high > low)) { if (volume) say("range", "fail", "Min must be below Max. The map still uses " + fmt(volume.cal_min) + " to " + fmt(volume.cal_max) + "."); return; }
    if ($("c-map-lock").checked) state.lockedRange = [low, high];
    if (volume) { showMapRange(volume, low, high); state.nv.updateGLVolume(); }
  });
  $("c-map-opacity").addEventListener("input", () => { const volume = state.volumes.feature; if (volume) { volume.opacity = Number($("c-map-opacity").value); state.nv.updateGLVolume(); } });
  $("c-map-threshold").addEventListener("change", () => {
    const volume = state.volumes.feature;
    if (volume) { showMapRange(volume, volume.robust_min, volume.robust_max); state.nv.updateGLVolume(); }
  });
  $("c-map-lock").addEventListener("change", () => {
    // Without a map there is no range to keep yet. The next map's range is then the one kept.
    const volume = state.volumes.feature;
    state.lockedRange = $("c-map-lock").checked && volume ? [volume.cal_min, volume.cal_max] : null;
  });
  for (const id of ["c-slice", "c-radiological"]) $(id).addEventListener("change", applyLayout);
  $("c-centroid").addEventListener("click", () => moveCrosshair(regionCentroid()));
  $("c-reset").addEventListener("click", () => resetView(state.nv));
  $("c-screenshot").addEventListener("click", () => {
    if (!state.nv || !state.detail) return;
    const feature = state.volumes.feature ? state.readoutNames[state.volumes.feature.id] : "image";
    const name = BLIND ? state.detail.region : regionName(state.detail);
    state.nv.saveScene(safeFileName("radiomicviz_" + name + "_" + feature) + ".png");
  });
  function updateLayerInfo() {
    const table = clear($("layer-info"));
    if (!state.detail) return;
    table.append(el("tr", null, ...["Layer", "Stage", "Shown", "Grid size", "Spacing (mm)", "Origin (mm)", "Voxels / labels", "Served as"].map((text) => el("th", { text }))));
    const shown = new Set(Object.values(state.volumes).filter(Boolean).map((volume) => volume.name));
    const layers = state.detail.layers.concat(state.featureLayers.filter((layer) => state.volumes.feature && layer.name === state.volumes.feature.name));
    for (const layer of layers) {
      const stats = state.statsCache[layerKey(layer)];
      const geometry = stats && stats.stats ? stats.stats.geometry : null;
      const counts = stats && stats.stats ? (stats.stats.labels ? Object.entries(stats.stats.labels).map(([label, count]) => label + ": " + count).join(", ") : "finite " + stats.stats.n_finite + ", non-finite " + stats.stats.n_nonfinite) : "";
      table.append(el("tr", null,
        el("td", { text: (layer.feature || layer.kind) + (layer.modality ? " (" + layer.modality + ")" : "") + (layer.method ? " " + layer.method : "") }),
        el("td", { text: layer.stage + ", " + (state.project ? state.project.variant : "") }),
        el("td", { text: shown.has(layer.name) ? "yes" : "" }),
        el("td", { text: geometry ? geometry.size.join(" x ") : (layer.available ? "" : whereabouts(layer)) }),
        el("td", { text: geometry ? geometry.spacing.map(fmt).join(", ") : "" }),
        el("td", { text: geometry ? geometry.origin.map(fmt).join(", ") : "" }),
        el("td", { text: counts }),
        el("td", { text: stats ? stats.served_as : "" })));
    }
  }

  // ------------------------------------------------------------------ region tables
  fillOptions("t-hab-method", HABITAT_METHODS);
  async function loadWholeTable() {
    const current = requests.whole();
    const box = clear($("t-whole"));
    $("t-whole-meta").textContent = "";
    let data;
    try {
      data = await api("/api/region/" + state.detail.rid + "/features/whole?modality=" + encodeURIComponent($("t-whole-modality").value));
    } catch (error) {
      if (current()) { state.wholeData = null; showError(box, error); }
      return;
    }
    if (!current()) return;
    state.wholeData = data;
    renderWholeTable();
  }
  // Keep the opened sections open when the table is drawn again for a filter or the next region.
  const openSections = new Set(["shape"]);
  function tableSection(name, title, found) {
    const section = el("details", { open: found || openSections.has(name) ? "" : null },
      el("summary", { text: title, onclick: () => { if (section.open) openSections.delete(name); else openSections.add(name); } }));
    return section;
  }
  function renderWholeTable() {
    const data = state.wholeData; const box = clear($("t-whole"));
    if (!data) return;
    const query = $("t-whole-search").value.toLowerCase();
    $("t-whole-meta").textContent = "Stage whole, variant " + data.variant + ", source " + data.source + ", reference status " + (data.reference_status || "unknown") +
      (data.error ? ", row note: " + data.error : "") + ". " + data.percentile_note;
    const identity = tableSection("identity", "Identity and status");
    const identityTable = el("table", { class: "grid" });
    for (const item of data.identity) identityTable.append(el("tr", null, el("td", { text: item.name }), el("td", { text: item.text })));
    identity.append(identityTable); box.append(identity);
    const diagnosed = data.diagnostics.filter((item) => item.name.toLowerCase().includes(query));
    const diagnostics = tableSection("diagnostics", "Diagnostics (" + diagnosed.length + ")", query && diagnosed.length);
    const diagnosticsTable = el("table", { class: "grid" });
    for (const item of diagnosed) diagnosticsTable.append(el("tr", null, el("td", { text: item.name }), el("td", { text: item.text })));
    diagnostics.append(diagnosticsTable); box.append(diagnostics);
    for (const featureClass of Object.keys(data.features)) {
      const section = tableSection(featureClass, featureClass, query);
      const table = el("table", { class: "grid" }, el("tr", null, ...["Image type", "Feature", "Value", "Cohort percentile (n)"].map((text) => el("th", { text }))));
      let count = 0;
      for (const [imageType, entries] of Object.entries(data.features[featureClass])) {
        for (const entry of entries) {
          if (query && !entry.name.toLowerCase().includes(query)) continue;
          count++;
          const value = entry.kind === "number" ? fmt(entry.value) : entry.kind === "nonfinite" ? entry.text + " (non-finite)" : entry.text;
          const rank = entry.cohort_percentile === null || entry.cohort_percentile === undefined ? "" : fmt(entry.cohort_percentile) + " (n=" + entry.cohort_n + ")";
          table.append(el("tr", null, el("td", { text: imageType }), el("td", { text: entry.name }), el("td", { text: value }), el("td", { text: rank })));
        }
      }
      if (count) { section.firstChild.textContent = featureClass + " (" + count + ")"; section.append(table); box.append(section); }
    }
  }
  $("t-whole-modality").addEventListener("change", loadWholeTable);
  $("t-whole-search").addEventListener("input", debounce(renderWholeTable, 200));
  async function loadHabitatTable() {
    const current = requests.habitatTable();
    const box = clear($("t-hab"));
    let data;
    try {
      data = await api("/api/region/" + state.detail.rid + "/features/habitat?method=" + encodeURIComponent($("t-hab-method").value) + "&modality=" + encodeURIComponent($("t-hab-modality").value));
    } catch (error) {
      if (current()) { state.habitatData = null; $("t-hab-meta").textContent = ""; showError(box, error); }
      return;
    }
    if (!current()) return;
    state.habitatData = data;
    $("t-hab-meta").textContent = "Stage habitat-features, variant " + data.variant + ", method " + data.method + ", modality " + data.modality + ". " + data.legacy_note;
    for (const id of ["t-hab-a", "t-hab-b"]) {
      const select = clear($(id));
      data.zones.forEach((zone, index) => select.append(option(index, zone.zone_name + " (" + zone.zone_status + ")")));
    }
    if (data.zones.length > 1) $("t-hab-b").value = "1";
    renderHabitatTable();
  }
  function renderHabitatTable() {
    const data = state.habitatData; const box = clear($("t-hab"));
    if (!data) return;
    const zones = el("table", { class: "grid" }, el("tr", null, ...["Zone", "Status", "Voxels (source grid)", "Voxels (habitat grid)", "Small", "Label", "Error"].map((text) => el("th", { text }))));
    for (const zone of data.zones) {
      zones.append(el("tr", null, el("td", { text: zone.zone_name }), el("td", null, statusChip(zone.zone_status || "not recorded", zone.error)),
        el("td", { text: zone.source_zone_voxels }), el("td", { text: zone.habitat_grid_voxels }), el("td", { text: zone.zone_flagged_small }),
        el("td", { text: zone.mask_label_value }), el("td", { text: zone.error })));
    }
    box.append(zones);
    const a = data.zones[Number($("t-hab-a").value)], b = data.zones[Number($("t-hab-b").value)];
    if (!a || !b) return;
    const table = el("table", { class: "grid" }, el("tr", null, ...["Feature", a.zone_name, b.zone_name, "Difference (second minus first)"].map((text) => el("th", { text }))));
    for (const featureClass of Object.keys(a.features)) {
      for (const [imageType, entries] of Object.entries(a.features[featureClass])) {
        const other = ((b.features[featureClass] || {})[imageType]) || [];
        for (const entry of entries) {
          const match = other.find((item) => item.name === entry.name);
          const difference = entry.kind === "number" && match && match.kind === "number" ? fmt(match.value - entry.value) : "";
          table.append(el("tr", null, el("td", { text: entry.name }), el("td", { text: entry.kind === "number" ? fmt(entry.value) : entry.text }),
            el("td", { text: match ? (match.kind === "number" ? fmt(match.value) : match.text) : "" }), el("td", { text: difference })));
        }
      }
    }
    box.append(el("h4", { text: "Zone comparison (differences are viewer-derived)" }), table);
  }
  for (const id of ["t-hab-method", "t-hab-modality"]) $(id).addEventListener("change", loadHabitatTable);
  for (const id of ["t-hab-a", "t-hab-b"]) $(id).addEventListener("change", renderHabitatTable);
  function renderZones() {
    const table = clear($("t-zones"));
    $("zones-note").textContent = state.detail.label_order_note;
    table.append(el("tr", null, ...["Method", "Zone", "Label value", "Voxels", "Chosen k", "Silhouette", "Valid"].map((text) => el("th", { text }))));
    for (const row of state.detail.habitat_index) {
      table.append(el("tr", null, ...[row.method, row.zone_name, row.mask_label_value, row.n_voxels, row.chosen_k, row.silhouette_score, row.habitat_valid].map((text) => el("td", { text }))));
    }
  }
  function renderUnits() {
    const table = clear($("t-units"));
    table.append(el("tr", null, ...["Stage", "Modality", "Method", "Recorded status", "Recorded reason", "Current observation", "Evidence", "Reference status", "Voxels", "Finished (UTC)"].map((text) => el("th", { text }))));
    for (const unit of state.detail.units) {
      table.append(el("tr", null, el("td", { text: STAGE_LABEL[unit.stage] }), el("td", { text: unit.modality || "" }), el("td", { text: unit.method || "" }),
        el("td", null, statusChip(unit.status, unit.reason)), el("td", { text: unit.reason }), el("td", { text: unit.observation }), el("td", { text: unit.evidence }),
        el("td", { class: unit.reference_status && unit.reference_status !== "reference-compatible" ? "badge-nonref" : "", text: unit.reference_status }),
        el("td", { text: unit.mask_voxels === null || unit.mask_voxels === undefined ? "" : unit.mask_voxels }), el("td", { text: unit.finished_utc || "" })));
    }
    const checks = clear($("t-checks"));
    checks.append(el("tr", null, ...["Source", "Check", "Status", "Measured", "Threshold", "Message"].map((text) => el("th", { text }))));
    for (const row of state.detail.input_checks.filter((item) => item.status !== "PASS")) {
      checks.append(el("tr", null, el("td", { text: "manifest" }), el("td", { text: row.check_id }), el("td", { text: row.status }), el("td", { text: row.measured_value }), el("td", { text: row.threshold }), el("td", { text: row.message })));
    }
    for (const row of state.detail.stage_checks) {
      checks.append(el("tr", null, el("td", { text: STAGE_LABEL[row.stage] }), el("td", { text: row.check_id }), el("td", { text: row.status }), el("td", { text: row.measured_value }), el("td", { text: row.threshold }), el("td", { text: row.message })));
    }
    const material = clear($("t-material"));
    const info = state.detail.materialization;
    if (info) {
      const { region } = info;
      const part = region.component_id !== null ? "component " + region.component_id : region.source_label !== null ? "label " + region.source_label : null;
      const rows = [["Stage", info.stage], ["Mode", info.mode], ["Connectivity", info.connectivity], ["Minimum region voxels", info.minimum_region_voxels],
        ["Source mask", info.source_mask], ["Source mask SHA-256", info.source_mask_sha256], ["Component or label", part],
        ["Voxels", region.n_voxels], ["Mask SHA-256", region.mask_sha256], ["Created (UTC)", info.created_utc],
        ["Excluded in this session", info.excluded_regions.map((item) => (item.region_id || "region") + " (" + item.n_voxels + " voxels)").join(", ") || "none"]];
      for (const [label, value] of rows) material.append(el("tr", null, el("td", { text: label }), el("td", { text: value === null ? "" : String(value) })));
    } else {
      material.append(el("tr", null, el("td", { text: "Masks were supplied as separate files; no materialization record." })));
    }
    requests.verify();
    // With --verify-integrity the server has already checked the files.
    if (state.detail.integrity) renderVerification(state.detail.integrity);
    else clear($("verify-result"));
  }
  function renderVerification(result) {
    const box = clear($("verify-result"));
    box.append(el("p", { class: result.failed ? "fail-text" : "", text: result.checked + " files checked, " + result.failed + " did not match. " + result.method }));
    const table = el("table", { class: "grid" }, el("tr", null, ...["Stage", "Modality", "Method", "File", "Matches"].map((text) => el("th", { text }))));
    for (const item of result.results) table.append(el("tr", null, ...[STAGE_LABEL[item.stage] || item.stage, item.modality || "", item.method || "", item.file, item.verified ? "yes" : "NO"].map((text) => el("td", { text }))));
    box.append(table);
  }
  $("verify").addEventListener("click", async () => {
    const current = requests.verify();
    const box = clear($("verify-result"));
    box.append(el("p", { class: "muted", text: "Verifying..." }));
    try {
      const result = await api("/api/region/" + state.detail.rid + "/verify", { method: "POST" });
      if (current()) renderVerification(result);
    } catch (error) { if (current()) showError(box, error); }
  });

  // ------------------------------------------------------------------ cohort
  function drawHistogram(canvas, data, label) {
    const context = canvas.getContext("2d");
    context.clearRect(0, 0, canvas.width, canvas.height);
    context.fillStyle = "#59636e"; context.font = "12px sans-serif";
    const counts = (data.histogram && data.histogram.counts) || [];
    const edges = (data.histogram && data.histogram.edges) || [];
    if (!counts.length) { context.fillText("No finite values.", 10, 20); return; }
    const left = 40, bottom = canvas.height - 30, width = canvas.width - 60, height = canvas.height - 50;
    const peak = Math.max(...counts);
    const step = width / counts.length;
    context.fillStyle = "#0b5cad";
    counts.forEach((count, index) => { const bar = (count / peak) * height; context.fillRect(left + index * step + 1, bottom - bar, Math.max(1, step - 2), bar); });
    context.fillStyle = "#1f2328";
    context.fillText(fmt(edges[0]), left, bottom + 14);
    context.fillText(fmt(edges[edges.length - 1]), left + width - 40, bottom + 14);
    context.fillText(label + " (n=" + data.n + ")", left, 14);
    if (data.selected_value !== null && data.selected_value !== undefined && isFinite(data.selected_value) && edges.length > 1) {
      const span = edges[edges.length - 1] - edges[0] || 1;
      const x = left + ((data.selected_value - edges[0]) / span) * width;
      context.strokeStyle = "#cf222e"; context.lineWidth = 2;
      context.beginPath(); context.moveTo(x, bottom); context.lineTo(x, 20); context.stroke();
    }
  }
  function loadCohortControls() {
    fillOptions("k-modality", state.project.counts.modalities);
    // The feature names are read again when the field is next used.
    requests.featureNames();
    clear($("k-features"));
  }
  fillOptions("k-method", HABITAT_METHODS);
  fillOptions("k-zone", ["peripheral_habitat", "central_habitat", "intermediate_habitat_1", "whole_lesion", "geometric_shell", "geometric_core"]);
  function cohortStageChanged() { for (const id of ["k-method", "k-zone"]) $(id).disabled = $("k-stage").value !== "habitat_features"; }
  $("k-stage").addEventListener("change", cohortStageChanged);
  cohortStageChanged();
  $("k-go").addEventListener("click", () => showDistribution());
  $("k-feature").addEventListener("keydown", (event) => { if (event.key === "Enter") showDistribution(); });
  function showDistribution() {
    const query = { stage: $("k-stage").value, modality: $("k-modality").value, feature: $("k-feature").value.trim() };
    if (query.stage === "habitat_features") Object.assign(query, { method: $("k-method").value, zone: $("k-zone").value });
    loadDistribution(query);
  }
  async function loadDistribution(query) {
    const current = requests.distribution(), rid = state.rid;
    state.chart = { query: query, rid: rid };
    const params = new URLSearchParams(query);
    if (rid) params.set("rid", rid);
    try {
      const data = await api("/api/cohort/distribution?" + params.toString());
      if (!current()) return;
      drawHistogram($("k-hist"), data, data.feature);
      const summary = data.summary ? "median " + fmt(data.summary.median) + ", IQR " + fmt(data.summary.q25) + " to " + fmt(data.summary.q75) + ", range " + fmt(data.summary.min) + " to " + fmt(data.summary.max) : "no finite values";
      $("k-meta").textContent = "Stage " + STAGE_LABEL[data.stage] + ", variant " + data.variant + ", modality " + data.modality + ": n=" + data.n + ", non-finite " + data.n_nonfinite +
        ", " + summary + (data.selected_percentile !== null ? ". Selected region percentile rank " + fmt(data.selected_percentile)
          : rid ? ". The selected region has no value here" : "") + ". Viewer-derived.";
    } catch (error) {
      if (!current()) return;
      const plot = $("k-hist");
      plot.getContext("2d").clearRect(0, 0, plot.width, plot.height);
      $("k-meta").textContent = "Could not load: " + error.message;
    }
  }
  $("k-feature").addEventListener("focus", async () => {
    if ($("k-features").children.length || !state.rid) return;
    const current = requests.featureNames();
    try {
      const data = await api("/api/region/" + state.rid + "/features/whole");
      if (!current()) return;
      for (const groups of Object.values(data.features)) for (const entries of Object.values(groups)) for (const entry of entries) $("k-features").append(option(entry.name));
    } catch (error) { /* the list stays empty; typing a column name still works */ }
  });
  async function loadCohortRegions() {
    const current = requests.cohort();
    try {
      const data = await api("/api/cohort/regions");
      if (!current()) return;
      drawHistogram($("k-sizes"), data.region_voxels, "region voxels");
      $("k-sizes-meta").textContent = "Region voxel counts from the manifest checks (n=" + data.region_voxels.n + "). Viewer-derived histogram.";
      const table = clear($("k-zones"));
      table.append(el("tr", null, ...["Method:zone", "n", "Median fraction", "Range"].map((text) => el("th", { text }))));
      for (const [key, value] of Object.entries(data.habitat_zone_fractions)) {
        table.append(el("tr", null, el("td", { text: key }), el("td", { text: value.n }), el("td", { text: value.summary ? fmt(value.summary.median) : "" }),
          el("td", { text: value.summary ? fmt(value.summary.min) + " to " + fmt(value.summary.max) : "" })));
      }
    } catch (error) { if (current()) $("k-sizes-meta").textContent = "Could not load: " + error.message; }
  }

  // ------------------------------------------------------------------ QC and provenance
  async function loadQc() {
    await loadQcRows(true);
    renderSoftware();
    loadDownloads();
  }
  async function loadQcRows(reset) {
    const current = requests.qc();
    const table = $("q-table"), more = $("q-more"), focused = document.activeElement === more;
    const params = new URLSearchParams();
    if ($("q-stage").value) params.set("stage", $("q-stage").value);
    if ($("q-status").value) params.set("status", $("q-status").value);
    if (!reset) params.set("offset", state.qcRows);
    // "Show more" continues the listed rows, so it must wait for a new list to arrive.
    more.disabled = true;
    try {
      const data = await api("/api/qc?" + params.toString());
      if (!current()) return;
      if (reset) {
        state.qcRows = 0;
        clear(table).append(el("tr", null, ...["Stage", "Kind", "Status", "Code", "Region", "Modality", "Method", "Measured", "Threshold", "Message"].map((text) => el("th", { text }))));
      }
      state.qcRows += data.rows.length;
      more.hidden = state.qcRows >= data.total;
      $("q-count").textContent = counted(data.total, "row") + (more.hidden ? "" : ", the first " + state.qcRows + " listed");
      for (const row of data.rows) {
        const link = row.rid ? el("a", { href: "#", text: "open", onclick: (event) => { event.preventDefault(); openRegion(row.rid); } }) : el("span", { text: "" });
        table.append(el("tr", null, el("td", { text: STAGE_LABEL[row.stage] || row.stage }), el("td", { text: row.kind }), el("td", { text: row.status }), el("td", { text: row.code }),
          el("td", null, link), el("td", { text: row.modality }), el("td", { text: row.method }), el("td", { text: row.measured_value }), el("td", { text: row.threshold }), el("td", { text: row.message })));
      }
    } catch (error) {
      if (!current()) return;
      if (reset) { $("q-count").textContent = ""; more.hidden = true; showError(table, error); }
      else $("q-count").textContent = "Could not load: " + error.message;
    }
    more.disabled = false;
    if (focused) more.focus();
  }
  for (const id of ["q-stage", "q-status"]) $(id).addEventListener("change", loadQc);
  $("q-more").addEventListener("click", () => loadQcRows(false));
  function renderSoftware() {
    const project = state.project; if (!project) return;
    const table = clear($("q-software"));
    table.append(el("tr", null, ...["Stage", "Ran", "Status", "Recorded protocol", "Reference compatible", "Deviations", "Preset SHA-256", "Software", "Finished (UTC)"].map((text) => el("th", { text }))));
    for (const stage of STAGES) {
      const info = project.stages[stage];
      const software = info.software ? Object.entries(info.software).map(([name, version]) => name + " " + version).join(", ") : "";
      table.append(el("tr", null, el("td", { text: STAGE_LABEL[stage] }), el("td", { text: info.ran ? "yes" : "no" }), el("td", { text: info.status || "not recorded" }), el("td", { text: [info.protocol_id, info.protocol_version].filter(Boolean).join(" ") || "not recorded" }),
        el("td", { class: info.reference_compatible === false ? "badge-nonref" : "", text: info.reference_compatible === null || info.reference_compatible === undefined ? "" : String(info.reference_compatible) }),
        el("td", { text: (info.reference_deviations || []).join("; ") }), el("td", { text: info.preset_sha256 || "not recorded" }), el("td", { text: software || "not recorded" }), el("td", { text: info.finished_utc || "" })));
    }
  }
  function summaryButtons() {
    const box = clear($("q-summary-buttons"));
    for (const stage of STAGES) {
      box.append(el("button", { type: "button", text: STAGE_LABEL[stage], onclick: async () => {
        const current = requests.summary();
        $("q-summary").textContent = "Reading saved report...";
        try {
          const data = await api("/api/summary/" + stage);
          if (!current()) return;
          $("q-summary").textContent = data.available ? data.note + "\n\n" + data.markdown : "No summary: " + data.message;
        } catch (error) { if (current()) $("q-summary").textContent = "Could not load: " + error.message; }
      } }));
    }
    const stages = $("q-stage");
    if (stages.options.length === 1) for (const stage of ["manifest"].concat(STAGES)) stages.append(option(stage, STAGE_LABEL[stage] || stage));
  }
  async function loadDownloads() {
    const current = requests.downloads();
    const list = clear($("q-downloads"));
    try {
      const data = await api("/api/downloads");
      if (!current()) return;
      if (data.blind) { list.append(el("li", { text: data.note })); return; }
      for (const file of data.files) list.append(el("li", null, el("a", { href: "/api/download/" + file.id, text: file.relative_path }), " (" + file.size_bytes + " bytes)"));
    } catch (error) { if (current()) showError(list, error); }
  }

  // ------------------------------------------------------------------ keyboard
  document.addEventListener("keydown", (event) => {
    // Leave Ctrl+P and other browser shortcuts alone.
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.target && /^(INPUT|SELECT|TEXTAREA)$/.test(event.target.tagName)) return;
    const rows = state.regions; const index = rows.findIndex((row) => row.rid === state.rid);
    if ((event.key === "j" || event.key === "k") && rows.length) {
      const next = event.key === "j" ? Math.min(rows.length - 1, index + 1) : Math.max(0, index - 1);
      // At the end of the list the open region stays as it is.
      if (next !== index || !state.detail) openRegion(rows[next].rid);
    } else if (!regionsVisible()) {
      // The other keys change the image, which only the Regions tab shows.
    } else if ((event.key === "n" || event.key === "p") && state.featureLayers.length) {
      const select = $("c-map-feature"); const current = state.featureLayers.findIndex((item) => item.id === select.value);
      const next = event.key === "n" ? Math.min(state.featureLayers.length - 1, current + 1) : Math.max(0, current - 1);
      if (next !== current) { select.value = state.featureLayers[next].id; chooseFeature(); }
    } else if (event.key === "o" && state.detail) {
      $("c-map").checked = !$("c-map").checked; loadFeature();
    } else if (event.key === "r") { resetView(state.nv); }
  });

  // ------------------------------------------------------------------ start
  async function start() {
    try {
      await loadProject();
      await loadStatus();
      await loadRegions(true);
      loadCohortControls();
      summaryButtons();
      if (state.regions.length) await openRegion(state.regions[0].rid, true);
    } catch (error) { showError($("banners"), error); }
    document.body.dataset.ready = "true";
  }
  window.addEventListener("error", (event) => { document.body.dataset.lastError = String(event.message || "error"); });
  start();
})();
