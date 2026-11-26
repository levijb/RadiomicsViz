"use strict";
(async function () {
  const get = (id) => document.getElementById(id);
  const chooser = get("overlay"), confirm = get("confirm-space"), message = get("relationship");
  async function checked(url, options) {
    const response = await fetch(url, options);
    if (!response.ok) throw new Error((await response.json()).message);
    return response;
  }
  function geometry(layer) {
    if (!layer.affine) return layer.title + " — " + layer.error;
    const matrix = layer.affine.map(row => row.map(n => Number(n.toPrecision(6))).join("  ")).join("\n");
    const units = layer.units === "unknown" ? "units unspecified, displayed as mm" : "mm";
    return layer.title + " · " + layer.size.join(" × ") + "\nVoxel to RAS (" + units + ")\n" + matrix;
  }
  async function files() {
    return (await checked("/api/files")).json();
  }
  try {
    const entries = await files();
    const [base, ...overlays] = entries;
    get("image-name").textContent = base.title;
    const nv = new niivue.Niivue({
      isNearestInterpolation: true, isForceMouseClickToVoxelCenters: true, isSliceMM: true,
      isColorbar: false, crosshairWidth: 0.5, crosshairWidthUnit: "percent",
    });
    await nv.attachToCanvas(get("gl"));
    nv.setSliceType(nv.sliceTypeAxial);
    const names = new Map();
    nv.onLocationChange = (location) => {
      const mm = Array.from(location.mm).slice(0, 3).map(n => Number(n.toFixed(3)));
      const rows = ["World (RAS mm)  " + mm.join(", ")];
      for (const sample of location.values) {
        if (names.has(sample.id)) rows.push(names.get(sample.id) + "  " + sample.value);
      }
      get("readout").textContent = rows.join("\n");
    };
    const url = layer => "/api/files/" + layer.id + "?revision=" + layer.revision;
    async function load(layer) {
      const bytes = await (await checked(url(layer))).arrayBuffer();
      const map = {image: "gray", mask: "red", labels: "warm", map: "viridis"};
      const discrete = layer.kind === "mask" || layer.kind === "labels";
      const volume = await nv.addVolumeFromUrl({url: bytes, name: layer.name, colormap: map[layer.kind],
        opacity: layer.kind === "image" ? 1 : 0.65, colorbarVisible: false, ignoreZeroVoxels: discrete});
      if (discrete) {
        volume.cal_min = 0.5;
        volume.cal_max = Math.max(1, volume.global_max);
        nv.updateGLVolume();
      }
      names.set(volume.id, layer.title);
      nv.createOnLocationChange();
      return volume;
    }
    function remove(volume) {
      names.delete(volume.id);
      nv.removeVolume(volume);
    }
    let background = null;
    let backgroundRevision = null;
    let overlay = null;
    let offeredRevision = null;
    for (const layer of overlays) chooser.add(new Option(layer.kind + " · " + layer.title, layer.id));
    async function select(approve, initialEntries) {
      chooser.disabled = true;
      confirm.hidden = true;
      const approval = approve ? offeredRevision : null;
      offeredRevision = null;
      try {
        if (overlay) {
          remove(overlay);
          overlay = null;
          nv.createOnLocationChange();
        }
        const [currentBase, ...currentOverlays] = initialEntries || await files();
        const layer = currentOverlays.find(item => item.id === chooser.value);
        get("geometry").textContent = [currentBase, ...(layer ? [layer] : [])].map(geometry).join("\n\n");
        message.textContent = "";
        if (backgroundRevision !== currentBase.revision || currentBase.error) {
          if (background) remove(background);
          background = null;
          backgroundRevision = null;
          get("readout").textContent = "";
          if (currentBase.error) throw new Error(currentBase.error);
          background = await load(currentBase);
          backgroundRevision = currentBase.revision;
        }
        if (!layer) return;
        if (layer.error) {
          message.textContent = "Overlay unavailable — " + layer.error;
          return;
        }
        if (approval === layer.revision) {
          await checked(url(layer), {method: "POST"});
          layer.confirmed = true;
        }
        if (!layer.confirmed) {
          message.textContent = "Common physical space is uncertain. Compare the spatial geometry before confirming.";
          offeredRevision = layer.revision;
          confirm.hidden = false;
          return;
        }
        overlay = await load(layer);
        message.textContent = "Showing " + layer.title;
      } catch (error) {
        message.textContent = error.message;
      } finally {
        chooser.disabled = false;
      }
    }
    chooser.addEventListener("change", () => select(false));
    confirm.addEventListener("click", () => select(true));
    await select(false, entries);
  } catch (error) {
    message.textContent = error.message;
  }
})();
