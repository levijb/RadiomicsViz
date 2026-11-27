"use strict";

(async function () {
  const get = id => document.getElementById(id);
  const canvas = get("gl");
  const picker = createZoneSelection(canvas);
  const regions = get("results-region"), images = get("results-image"), overlays = get("results-overlay");
  const refresh = get("results-rescan"), message = get("results-message");
  const reports = new Set(["recorded_qc", "summary", "provenance"]);
  const blind = document.body.dataset.blind === "true";
  let results, region;
  const names = new Map();
  const nv = new niivue.Niivue({
    isNearestInterpolation: true, isForceMouseClickToVoxelCenters: true, isSliceMM: true,
    isColorbar: false, crosshairWidth: 0.5, crosshairWidthUnit: "percent",
  });

  async function request(url) {
    const response = await fetch(url);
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
    get("results-report").hidden = true;
    for (const [scope, files] of [["run", results.artifacts], [region?.id, region?.layers || []]]) {
      for (const file of files) {
        const row = table.insertRow();
        const name = row.insertCell();
        name.textContent = file.name;
        row.insertCell().textContent = file.role;
        row.insertCell().textContent = file.availability;
        if (!blind && reports.has(file.role) && file.availability === "present") {
          const open = document.createElement("button");
          open.textContent = file.name;
          open.addEventListener("click", async () => {
            const output = get("results-report");
            output.hidden = false;
            output.textContent = "";
            try {
              const data = await (await request("/api/results/report/" + scope + "/" + file.id)).json();
              output.textContent = data.text;
            } catch (error) {
              output.textContent = error.message;
            }
          });
          name.replaceChildren(open);
        }
      }
    }
  }

  function layerUrl(layer) {
    return "/api/results/" + region.id + "/layer/" + layer.id;
  }

  async function draw(layer, background) {
    const url = layerUrl(layer) + (background ? "?background=" + background.id : "");
    const bytes = await (await request(url)).arrayBuffer();
    const color = {image: "gray", labels: "warm", mask: "red", map: "viridis"};
    const volume = await nv.addVolumeFromUrl({url: bytes, name: "artifact.nii", colormap: color[layer.role],
      opacity: background ? 0.65 : 1, colorbarVisible: false});
    names.set(volume.id, layer.name);
    if (layer.role === "labels" || layer.role === "mask") {
      volume.cal_min = 0.5;
      volume.cal_max = Math.max(1, volume.global_max);
      nv.updateGLVolume();
    }
    nv.createOnLocationChange();
    return volume;
  }

  async function renderVolumes() {
    picker.setLayer(null);
    for (const volume of nv.volumes.slice()) nv.removeVolume(volume);
    names.clear();
    get("readout").textContent = "";
    get("results-legend").textContent = "";
    if (!region) return;
    const image = region.layers.find(layer => layer.id === images.value);
    const overlay = region.layers.find(layer => layer.id === overlays.value);
    const background = image?.availability === "present" ? image : null;
    if (background) await draw(background);
    if (image && !background) message.textContent = image.name + " — " + image.availability;
    if (!overlay) return;
    if (overlay.availability !== "present") {
      message.textContent = overlay.name + " — " + overlay.availability;
      return;
    }
    const volume = await draw(overlay, background);
    if (overlay.role !== "labels") return;
    const labels = new Map(Object.entries(overlay.labels));
    if (!labels.size) {
      for (const label of volume.img) {
        if (label !== 0) labels.set(String(label), "");
        if (labels.size === 32) break;
      }
    }
    get("results-legend").textContent = [...labels].map(([label, name]) => name ? label + " " + name : "Label " + label).join(" · ");
    picker.setLayer({viewer: nv, volume, url: layerUrl(overlay) + "/zone", bindings: overlay.bindings,
      modalities: overlay.measurement_modalities});
  }

  function chooseRegion() {
    region = results.regions.find(item => item.id === regions.value);
    const layers = region?.layers || [];
    const sources = layers.filter(layer => layer.role === "image");
    options(images, sources, "None");
    options(overlays, layers.filter(layer => ["labels", "mask", "map"].includes(layer.role)), "None");
    if (!images.value) images.value = (sources.find(layer => layer.modality === "T1" && layer.availability === "present")
      || sources.find(layer => layer.availability === "present"))?.id || "";
    listFiles();
  }

  async function update(change) {
    for (const control of [regions, images, overlays, refresh]) control.disabled = true;
    picker.setLayer(null);
    message.textContent = "";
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
      if (change !== "layer") chooseRegion();
      await renderVolumes();
    } catch (error) {
      message.textContent = error.message;
    } finally {
      for (const control of [regions, images, overlays, refresh]) control.disabled = false;
    }
  }

  regions.addEventListener("change", () => update("region"));
  images.addEventListener("change", () => update("layer"));
  overlays.addEventListener("change", () => update("layer"));
  refresh.addEventListener("click", () => update("refresh"));
  try {
    await nv.attachToCanvas(canvas);
    nv.setSliceType(nv.sliceTypeAxial);
    nv.onLocationChange = location => {
      const mm = Array.from(location.mm).slice(0, 3).map(value => Number(value.toFixed(3)));
      get("readout").textContent = ["World (RAS mm) " + mm.join(", "), ...location.values
        .filter(sample => names.has(sample.id)).map(sample => names.get(sample.id) + ": " + sample.value)].join(" · ");
    };
    await update("refresh");
  } catch (error) {
    message.textContent = error.message;
  }
})();
