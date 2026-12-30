"use strict";

// A cut through the 3D view, along one of the image's axes, that shows what lies inside.

function drawWithCut(viewer) {
  // `viewer.cut` is null, or has the axis (0, 1 or 2: towards right, anterior or superior), a place in RAS mm,
  // whether the part above that place stays instead of the one below, and whether overlays are cut too. The voxel
  // that holds the place is the last one that stays.
  // NiiVue has the cut only while it draws the 3D view: the wheel and the right mouse button would move it otherwise.
  viewer.cut = null;
  viewer.opts.clipPlaneColor = [0, 0, 0, 0];
  const draw = viewer.draw3D.bind(viewer);

  function pick(args, away) {
    // A double-click asks NiiVue for the place under the pointer. It can find an overlay in the part that was cut
    // away, and then has to look again, for the first layer alone.
    const {scene, uiData, gl, pickingImageShader} = viewer, before = scene.crosshairPos;
    const count = overlays => {
      pickingImageShader.use(gl);
      gl.uniform1f(pickingImageShader.uniforms.overlays, overlays);
    };
    draw(...args);
    if (!away(scene.crosshairPos)) return;
    scene.crosshairPos = before;
    uiData.mouseDepthPicker = true;
    count(0);
    try {
      draw(...args);
    } finally {
      count(viewer.overlays.length);
    }
  }

  viewer.draw3D = (...args) => {
    const {cut, scene, opts} = viewer;
    if (!cut) return draw(...args);
    const whole = scene.clipPlaneDepthAziElevs, {isClipAllVolumes} = opts;
    const size = viewer.volumes[0].dimsRAS[cut.axis + 1];
    const voxel = Math.floor(viewer.mm2frac(cut.world, 0, true)[cut.axis] * size);
    // NiiVue looks for the first voxel behind the cut in steps of almost two, so what it shows can lie one voxel
    // further in. A cut along the image's own face can go wrong, and one beyond it leaves everything or nothing.
    let share = (voxel + (cut.flip ? 0 : 1)) / size;
    if (share <= 0) share = -0.01;
    else if (share >= 1) share = 1.01;
    const turned = cut.flip ? 180 : 0;
    const direction = [[90 + turned, 0], [180 + turned, 0], [0, cut.flip ? -90 : 90]][cut.axis];
    scene.clipPlaneDepthAziElevs = [[(cut.flip ? -1 : 1) * (share - 0.5), ...direction]];
    opts.isClipAllVolumes = cut.overlays;
    try {
      if (!cut.overlays || !viewer.uiData.mouseDepthPicker) return draw(...args);
      // A place comes back in steps of 1/255 of the image.
      return pick(args, at => (cut.flip ? share - at[cut.axis] : at[cut.axis] - share) > 0.5 / size + 1 / 255);
    } finally {
      scene.clipPlaneDepthAziElevs = whole;
      opts.isClipAllVolumes = isClipAllVolumes;
    }
  };
}

function createCutControls(viewer) {
  const get = id => document.getElementById(id);
  const buttons = Array.from(document.querySelectorAll("[data-cut]"));
  const controls = get("cut-controls"), depth = get("cut-depth"), place = get("cut-place");
  const follow = get("cut-follow"), overlays = get("cut-overlays");
  let shown = "";

  const crosshair = () => Array.from(viewer.scene.crosshairPos).slice(0, 3);
  const size = axis => viewer.volumes[0].dimsRAS[axis + 1];
  // The voxel of the first layer that holds a share of its axis, as stepCrosshair() counts it.
  const voxel = (share, axis) => Math.min(size(axis) - 1, Math.max(0, Math.round(share * size(axis) - 0.5)));

  function through(axis, index) {
    // The middle of a voxel. Its other two coordinates are the crosshair's: along a tilted image, mm depend on them.
    const share = crosshair();
    share[axis] = (index + 0.5) / size(axis);
    return Array.from(viewer.frac2mm(share, 0, true)).slice(0, 3);
  }

  function change(cut) {
    viewer.cut = cut && {...viewer.cut, ...cut};
    viewer.drawScene();
  }

  function facesCamera(axis) {
    // Whether the camera looks at the cut when the part below it stays.
    const azimuth = viewer.scene.renderAzimuth * Math.PI / 180, elevation = viewer.scene.renderElevation * Math.PI / 180;
    return [-Math.sin(azimuth) * Math.cos(elevation), -Math.cos(azimuth) * Math.cos(elevation), Math.sin(elevation)][axis] >= 0;
  }

  function show() {
    // Without an image there is nothing to cut. The cut is back with the next one.
    const cut = viewer.volumes.length ? viewer.cut : null;
    const index = cut && voxel(viewer.mm2frac(cut.world, 0, true)[cut.axis], cut.axis);
    const next = JSON.stringify([cut, cut && size(cut.axis), index]);
    if (next === shown) return;
    shown = next;
    for (const button of buttons) button.setAttribute("aria-pressed", String(button.dataset.cut === String(cut?.axis ?? "")));
    controls.hidden = !cut;
    if (!cut) return;
    depth.max = String(size(cut.axis) - 1);
    depth.value = String(index);
    place.value = "RAS"[cut.axis] + " " + Number(cut.world[cut.axis].toFixed(1)) + " mm";
    depth.setAttribute("aria-valuetext", place.value);
  }

  const draw = viewer.drawScene;
  viewer.drawScene = (...args) => {
    const cut = viewer.cut;
    if (cut && viewer.volumes.length) {
      // Another image may not reach the place of the cut. It then starts at the crosshair again.
      const share = viewer.mm2frac(cut.world, 0, true)[cut.axis];
      if (follow.checked || share < 0 || share >= 1) {
        const world = through(cut.axis, voxel(crosshair()[cut.axis], cut.axis));
        if (world.some((value, axis) => value !== cut.world[axis])) viewer.cut = {...cut, world};
      }
    }
    show();
    return draw(...args);
  };

  for (const button of buttons) {
    button.addEventListener("click", () => {
      if (!viewer.volumes.length) return;
      if (!button.dataset.cut) {
        change(null);
        return show();
      }
      const axis = Number(button.dataset.cut);
      if (viewer.cut?.axis === axis) return;
      // It starts at the crosshair, with the side taken away that lies before the inside.
      change({axis, flip: !facesCamera(axis), overlays: overlays.checked, world: through(axis, voxel(crosshair()[axis], axis))});
    });
  }
  depth.addEventListener("input", () => {
    follow.checked = false;
    change({world: through(viewer.cut.axis, depth.valueAsNumber)});
  });
  follow.addEventListener("change", () => viewer.drawScene());
  overlays.addEventListener("change", () => change({overlays: overlays.checked}));
  get("cut-flip").addEventListener("click", () => change({flip: !viewer.cut.flip}));
}
