"use strict";
(async function () {
  const get = (id) => document.getElementById(id);
  const dataset = get("dataset-choices");
  if (dataset) {
    const fields = ["subject", "visit", "image"];
    fields.forEach((field, index) => get("dataset-" + field).addEventListener("change", () => {
      const query = new URLSearchParams();
      for (const name of fields.slice(0, index + 1)) {
        const value = get("dataset-" + name).value;
        if (value) query.set(name, value);
      }
      window.location.search = query.toString();
    }));
    // After the Back button, a browser can show the choice that left this page instead of the image it holds.
    window.addEventListener("pageshow", () => {
      for (const field of fields) {
        const select = get("dataset-" + field);
        select.value = select.querySelector("option[selected]")?.value ?? "";
      }
    });
    if (!dataset.dataset.image) return;
  }
  const chooser = get("overlay"), message = get("relationship");
  const workspace = document.body.classList.contains("loose-viewer");
  const order = get("confirm-order"), independent = get("independent-overlay");
  async function checked(url, options) {
    const response = await viewerFetch(url, options);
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
    const query = dataset ? "?image=" + encodeURIComponent(dataset.dataset.image) : "";
    return (await checked("/api/files" + query)).json();
  }
  try {
    const entries = await files();
    const [base, ...overlays] = entries;
    get("image-name").textContent = base.title;
    const nv = createNiivue({
      isNearestInterpolation: true, isForceMouseClickToVoxelCenters: true, isSliceMM: true,
      isColorbar: false, crosshairWidth: 0.5, crosshairWidthUnit: "percent",
    });
    await nv.attachToCanvas(get("gl"));
    if (workspace) bindWorkspaceControls(nv);
    else nv.setSliceType(nv.sliceTypeAxial);
    const displayed = new Map();
    nv.onLocationChange = (location) => {
      const mm = Array.from(location.mm).slice(0, 3).map(n => Number(n.toFixed(3)));
      const rows = ["Position (RAS mm)  " + mm.join(", ")];
      for (const sample of location.values) {
        const layer = displayed.get(sample.id);
        if (layer && voxelInLayer(layer.volume, sample.vox)) rows.push(layer.name + "  " + formatValue(sample.value, layer.volume));
      }
      get("readout").textContent = rows.join("\n");
    };
    let lost = "";
    const renderer = createFrameRenderer(nv, displayed, get("readout"), {positionLost: text => { lost = text; }});
    function commit(render, drawn) {
      lost = "";
      const committed = render.commit(drawn);
      if (lost) {
        message.classList.add("warn-text");
        message.textContent = [message.textContent, lost].filter(Boolean).join(" ");
      }
      return committed;
    }
    const nav = createFrameNavigation(nv, () => select(), Boolean(dataset) || workspace);
    const url = (layer, frame = 0, solo = false) => "/api/files/" + layer.id + "?revision="
      + (solo ? layer.standalone_revision : layer.revision) + "&frame=" + frame + (solo ? "&independent=1" : "");
    let offeredRevision = null;
    function addOptions(layers) {
      for (const layer of layers) chooser.add(new Option(layer.kind + " · " + layer.title, layer.id));
    }
    addOptions(overlays);
    async function select(confirmOrder, initialEntries) {
      const render = renderer.next();
      const confirmedRevision = confirmOrder ? offeredRevision : null;
      order.hidden = true;
      offeredRevision = null;
      const drawn = [];
      let frame;
      try {
        const [currentBase, ...currentOverlays] = initialEntries || await files();
        if (!render.current()) return;
        const layer = currentOverlays.find(item => item.id === chooser.value);
        const solo = layer?.sequence && independent.checked;
        get("independent-control").hidden = !layer?.sequence;
        get("geometry").textContent = [currentBase, ...(layer ? [layer] : [])].map(geometry).join("\n\n")
          + (layer ? gridDetails(layer) : "");
        message.textContent = "";
        message.classList.remove("warn-text");
        const driver = solo ? layer : currentBase;
        frame = nav.choose(driver, Boolean(solo));
        nav.pending();
        if (!solo && driver.error) throw new Error(driver.error);
        drawn.push(await render.load(driver, url(driver, frame, solo), false));
        if (!render.current()) return;
        if (solo) {
          message.textContent = "Inspecting " + layer.title + " independently";
        } else if (layer?.error) {
          message.textContent = "Overlay unavailable — " + layer.error;
        } else if (layer) {
          if (confirmedRevision === layer.revision) {
            await checked(url(layer) + "&same_order=1", {method: "POST"});
            if (!render.current()) return;
            layer.same_order = true;
          }
          offeredRevision = layer.revision;
          const warning = gridWarning(layer);
          message.classList.toggle("warn-text", Boolean(warning));
          if (layer.sequence && !layer.same_order) {
            const frames = layer.can_pair
              ? "No confirmed frame correspondence. Inspect the overlay independently or confirm same-order correspondence."
              : "No confirmed frame correspondence. Inspect the overlay independently.";
            message.textContent = [warning, frames].filter(Boolean).join(" ");
            order.hidden = !layer.can_pair;
          } else {
            drawn.push(await render.load(layer, url(layer, layer.sequence ? frame : 0), true));
            if (!render.current()) return;
            message.textContent = warning;
          }
        }
        if (commit(render, drawn)) nav.display(frame);
      } catch (error) {
        if (!render.current()) return;
        message.classList.remove("warn-text");
        message.textContent = error.message;
        commit(render, drawn);
        if (drawn.length) nav.display(frame);
        else nav.failed();
      }
    }
    function changeOverlay() {
      independent.checked = false;
      select();
    }
    chooser.addEventListener("change", changeOverlay);
    independent.addEventListener("change", () => select());
    order.addEventListener("click", () => select(true));
    get("reset-view").addEventListener("click", () => resetView(nv));
    await select(null, entries);
    chooser.disabled = false;
    document.addEventListener("viewer-layers-added", event => {
      const layers = event.detail;
      addOptions(layers);
      chooser.value = layers[0].id;
      changeOverlay();
    });
    for (const action of document.querySelectorAll("[data-overlay]")) setControlAvailable(action, true);
  } catch (error) {
    message.textContent = error.message;
  }
})();
