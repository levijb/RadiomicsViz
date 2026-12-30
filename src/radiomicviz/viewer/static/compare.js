"use strict";

// A second viewer beside the first one, for one more scan. Both show the same place at the same size: the
// crosshair, the zoom, the panning and the view mode of either one go to the other. Places are matched by the
// files' own RAS coordinates. Nothing is registered. A switch between the two lets each have a crosshair of
// its own, at the same size.

function createCompareView({viewer, options, onValue, onTone}) {
  const get = id => document.getElementById(id);
  const host = document.querySelector(".results-canvas");
  const frame = get("view-compare"), link = get("compare-link");
  const firstName = get("view-name"), secondName = get("compare-name");
  const section = get("compare-panel");
  let second, preparing, renderer, redraw;
  // The scan on display, and whether the second viewer is being set up or moved to where the first one is.
  // What it draws meanwhile is not a change of its own for the first one to follow.
  let shown = null, placing = false;
  // A scan that arrives after another one was chosen, or none, must not be shown.
  const latest = latestRequest();
  // For each viewer, the view that it last had or was last given.
  const seen = new Map();
  // Whether both viewers show one place. The page keeps the choice while its tab is open.
  let linked = sessionStorage.getItem("rvz-compare-apart") !== "true";

  function showLink() {
    link.setAttribute("aria-pressed", String(linked));
    link.textContent = linked ? "Linked" : "Unlinked";
    link.title = linked ? "Both scans show the same place. Press to give each one a crosshair of its own."
      : "Each scan has a crosshair of its own. Press to show the same place in both.";
  }
  showLink();

  // The second scan's contrast. Gradients are shared by all viewers of a page, so the first one serves.
  const panel = document.createElement("fieldset");
  const title = document.createElement("legend");
  const grid = createGridDetails();
  const tone = createToneControls({nv: viewer, changed: ({drag, save}) => {
    if (drag) return redraw.beginDrag(drag);
    redraw.schedule();
    if (save) onTone();
  }});
  panel.append(title, grid.node, tone.node);
  section.append(panel);

  const center = of => Array.from(of.volumes[0].convertFrac2MM([0.5, 0.5, 0.5], true)).slice(0, 3);
  const view = of => JSON.stringify([Array.from(of.scene.pan2Dxyzmm), [...of.paneCameras], of.opts.sliceType,
    of.large, of.sheet, of.opts.isRadiologicalConvention, of.scene.renderAzimuth, of.scene.renderElevation,
    of.scene.volScaleMultiplier, of.cut]);

  function give(from, to) {
    // Each viewer centers its panes on its own image. The other one's camera is moved by the distance
    // between the two centers, so that one place lies at one spot in both.
    const here = center(from), there = center(to);
    const move = camera => [...there.map((value, axis) => camera[axis] + value - here[axis]), camera[3]];
    to.scene.pan2Dxyzmm = move(from.scene.pan2Dxyzmm);
    to.paneCameras.clear();
    for (const [pane, camera] of from.paneCameras) to.paneCameras.set(pane, move(camera));
    to.opts.sliceType = from.opts.sliceType;
    to.large = from.large;
    // Places in mm, so that both show the same slices and are cut in the same place.
    to.sheet = from.sheet;
    to.cut = from.cut;
    to.opts.isRadiologicalConvention = from.opts.isRadiologicalConvention;
    to.scene.renderAzimuth = from.scene.renderAzimuth;
    to.scene.renderElevation = from.scene.renderElevation;
    to.scene.volScaleMultiplier = from.scene.volScaleMultiplier;
    seen.set(to, view(to));
  }

  function watch(of) {
    // After a viewer has drawn, a view that it changed itself goes to the other one.
    const draw = of.drawScene;
    of.drawScene = (...args) => {
      let result = draw(...args);
      if (!shown || placing || !viewer.volumes.length || !second.volumes.length) return result;
      // NiiVue moves the camera of a drag with the middle button after it has drawn. Draw this viewer
      // where its camera is now, so that both show the same.
      if (view(of) !== seen.get(of) && of.uiData.isDragging) result = draw(...args);
      if (view(of) !== seen.get(of)) {
        seen.set(of, view(of));
        const other = of === viewer ? second : viewer;
        give(of, other);
        other.drawScene();
      }
      return result;
    };
  }
  watch(viewer);

  function place(world) {
    // Put the second viewer's crosshair where the first one's is, or as near as its image reaches.
    const fraction = Array.from(second.mm2frac(world, 0, true)).slice(0, 3);
    const inside = positionInVolume(fraction);
    frame.classList.toggle("is-outside", !inside);
    secondName.textContent = secondName.title = shown.name + (inside ? "" : " (outside this image)");
    second.scene.crosshairPos = inside || fraction.map(value => Math.min(1, Math.max(0, value)));
    placing = true;
    try {
      second.drawScene();
      second.createOnLocationChange();
    } finally {
      placing = false;
    }
    if (!inside) onValue(shown.name + "  |  outside this image");
  }

  function apart() {
    // The second viewer keeps the crosshair that it has, and its line of the readout says where that is.
    frame.classList.remove("is-outside");
    secondName.textContent = secondName.title = shown.name;
    second.createOnLocationChange();
  }

  function moved(location) {
    if (!shown || !viewer.volumes.length) return;
    if (placing || !linked) {
      const [sample] = location.values;
      const where = linked ? ""
        : "  |  RAS " + Array.from(location.mm).slice(0, 3).map(value => Number(value.toFixed(3))).join(", ");
      if (sample) {
        onValue(shown.name + "  |  Voxel intensity: " + formatValue(sample.value, shown.item.volume) + where);
      }
      return;
    }
    // The user moved the second viewer. The first one goes there, as far as its image reaches, and then
    // tells this one where it is.
    const world = Array.from(location.mm).slice(0, 3);
    viewer.scene.crosshairPos = Array.from(viewer.mm2frac(world, 0, true)).slice(0, 3)
      .map(value => Math.min(1, Math.max(0, value)));
    viewer.drawScene();
    viewer.createOnLocationChange();
  }

  async function prepare() {
    // NiiVue needs a canvas with a size, so the second viewer is made when it is first shown.
    const created = createNiivue(options);
    // The view mode is the page's, whichever viewer's button asks for it.
    created.enlarge = viewer.enlarge;
    await created.attachToCanvas(get("gl-compare"));
    bindWorkspacePanes(created, get("results-crosshairs"),
      {overlay: "slice-crosshairs-compare", beside: () => (shown ? viewer : null)});
    renderer = createFrameRenderer(created);
    redraw = scheduleLayerRedraw(created);
    created.onLocationChange = moved;
    // The right mouse button and a double-click set its contrast.
    created.onIntensityChange = volume => tone.adopt(volume.cal_min, volume.cal_max);
    watch(created);
    second = created;
  }

  link.addEventListener("click", () => {
    linked = !linked;
    sessionStorage.setItem("rvz-compare-apart", String(!linked));
    showLink();
    if (!shown || !viewer.volumes.length) return;
    if (linked) place(Array.from(viewer.frac2mm(viewer.scene.crosshairPos, 0, true)).slice(0, 3));
    else apart();
  });

  function open(visible) {
    frame.hidden = link.hidden = firstName.hidden = section.hidden = !visible;
    host.classList.toggle("is-comparing", visible);
  }

  function hide() {
    latest();
    open(false);
    if (!shown) return;
    shown = null;
    renderer.next().commit([]);
    tone.hide();
    onValue("");
    viewer.resizeListener();
    viewer.drawScene();
  }
  open(false);

  return {
    // The viewer that is shown beside the given one, if any.
    partner: of => (shown ? (of === viewer ? second : viewer) : null),
    get viewer() { return shown ? second : null; },
    // The name of the scan that it shows.
    get name() { return shown ? shown.name : ""; },
    // Show a scan beside the first viewer. `layer` is the file's entry, `url` gives its volume, `settings`
    // holds its contrast, and `beside` names what the first viewer shows. Resolves to false if a later
    // call has taken over.
    async show({layer, url, settings, beside}) {
      const current = latest();
      let item, render;
      try {
        open(true);
        await (preparing ||= prepare());
        if (!current()) return false;
        render = renderer.next();
        item = await render.load(layer, url, false);
      } catch (error) {
        // An answer that comes after another scan was chosen is not this call's to report.
        if (!current()) return false;
        if (!shown) open(false);
        throw error;
      }
      if (!item || !current()) return false;
      if (!viewer.volumes.length) {
        // The first viewer was emptied meanwhile, and there is nothing to lie beside.
        hide();
        return false;
      }
      // The scan that is on display already, drawn again because the first viewer's layers changed.
      const again = shown?.item.id === item.id;
      shown = {item, name: item.name};
      firstName.textContent = firstName.title = beside;
      title.textContent = item.name;
      // What the page was told about the file, or else what the file's header says.
      grid.text.textContent = describeGrid(layer.affine ? {...layer, title: item.name} : volumeGrid(item.name, item.volume));
      tone.show(item, settings, item.name);
      placing = true;
      try {
        render.commit([item]);
        viewer.resizeListener();
        second.resizeListener();
      } finally {
        placing = false;
      }
      give(viewer, second);
      seen.set(viewer, view(viewer));
      // It starts where the first viewer is. On its own, it then keeps the place that it has.
      if (linked || !again) place(Array.from(viewer.frac2mm(viewer.scene.crosshairPos, 0, true)).slice(0, 3));
      if (!linked) apart();
      viewer.drawScene();
      return true;
    },
    hide,
    // The first viewer's crosshair moved.
    locate(location) {
      if (shown && linked) place(Array.from(location.mm).slice(0, 3));
    },
  };
}
