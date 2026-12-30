"use strict";

// The slice sheet: many slices of the image on one page, each with its place in mm.

function createSheetControls(viewer) {
  // `viewer.sheet` is null while the sheet is closed. Otherwise it has the slices' type, and for each of them a place
  // in RAS mm, in its middle. Another scan beside this one shows the same places (compare.js). panes.js draws them.
  const get = id => document.getElementById(id);
  const controls = get("sheet-controls"), count = get("sheet-count"), number = get("sheet-number");
  const ends = [get("sheet-first"), get("sheet-last")], note = get("sheet-note");
  const planes = Array.from(document.querySelectorAll("[data-plane]"));
  let on = false, type = viewer.sliceTypeAxial, wanted = count.valueAsNumber;
  // For each type, the first and the last slice of the sheet, counted in voxels of the image that has this grid.
  const ranges = new Map();
  let grid = "";
  viewer.sheet = null;

  const axis = () => (type === viewer.sliceTypeAxial ? 2 : type === viewer.sliceTypeCoronal ? 1 : 0);
  const size = () => viewer.volumes[0].dimsRAS[axis() + 1];
  const round = value => Number(value.toFixed(1));

  function place(slice) {
    const share = [0.5, 0.5, 0.5];
    share[axis()] = (slice + 0.5) / size();
    return Array.from(viewer.frac2mm(share, 0, true)).slice(0, 3);
  }

  function nearest(mm) {
    const last = size() - 1, start = place(0)[axis()], end = place(last)[axis()];
    return last ? Math.min(last, Math.max(0, Math.round((mm - start) / (end - start) * last))) : 0;
  }

  function filled() {
    // From the first to the last slice with something to see. In a scan, a look at some of the voxels is enough for
    // that, and a few bright ones can be noise. In a mask or a label map, each voxel with a label counts.
    const volume = viewer.volumes[0], sizes = volume.dimsRAS.slice(1, 4), through = axis();
    const [across, up] = [0, 1, 2].filter(index => index !== through);
    const {hasLabels} = volume;
    const steps = [across, up].map(index => (hasLabels ? 1 : Math.max(1, Math.floor(sizes[index] / 48))));
    const dark = volume.cal_min + 0.1 * (volume.cal_max - volume.cal_min);
    const seen = slice => {
      const voxel = [0, 0, 0];
      let bright = 0, all = 0;
      voxel[through] = slice;
      for (voxel[across] = 0; voxel[across] < sizes[across]; voxel[across] += steps[0]) {
        for (voxel[up] = 0; voxel[up] < sizes[up]; voxel[up] += steps[1]) {
          all += 1;
          const value = volume.getValue(...voxel);
          if (hasLabels && value) return true;
          if (value > dark) bright += 1;
        }
      }
      return !hasLabels && bright > all / 100;
    };
    let first = 0, last = sizes[through] - 1;
    while (first < last && !seen(first)) first += 1;
    while (last > first && !seen(last)) last -= 1;
    return first < last ? [first, last] : [0, sizes[through] - 1];
  }

  function refresh() {
    if (!on || !viewer.volumes.length) {
      viewer.sheet = null;
      return;
    }
    const {dimsRAS, matRAS} = viewer.volumes[0];
    const current = JSON.stringify([Array.from(dimsRAS), Array.from(matRAS)]);
    if (current !== grid) {
      // The slices of another grid lie in other places.
      grid = current;
      ranges.clear();
      viewer.sheet = null;
    }
    if (viewer.sheet) return;
    if (!ranges.has(type)) ranges.set(type, filled());
    const [first, last] = ranges.get(type), room = last - first + 1;
    const shown = Math.min(wanted, room), step = shown > 1 ? (last - first) / (shown - 1) : 0;
    viewer.sheet = {type, places: Array.from({length: shown}, (_, index) => place(first + Math.round(index * step)))};
    count.min = String(Math.min(4, room));
    count.max = String(Math.min(60, room));
    count.value = number.value = String(shown);
    ends.forEach((end, index) => { end.value = String(round(place([first, last][index])[axis()])); });
    for (const plane of planes) plane.setAttribute("aria-pressed", String(Number(plane.dataset.plane) === type));
    const apart = shown > 1 ? Math.hypot(...place(1).map((value, index) => value - place(0)[index])) * step : 0;
    note.textContent = (step === 1 ? "Every slice, " + round(apart) + " mm apart. " : step ? "One slice every "
      + round(apart) + " mm. " : "") + "Click a slice to go there, double-click to open it.";
  }

  function change() {
    viewer.sheet = null;
    viewer.drawScene();
  }

  const draw = viewer.drawScene;
  viewer.drawScene = (...args) => {
    refresh();
    return draw(...args);
  };

  for (const plane of planes) {
    plane.addEventListener("click", () => {
      type = Number(plane.dataset.plane);
      change();
    });
  }
  count.addEventListener("input", () => {
    wanted = count.valueAsNumber;
    change();
  });
  for (const end of ends) {
    end.addEventListener("change", () => {
      if (!viewer.sheet) return;
      const found = ends.map(({value}, index) => (value === "" ? ranges.get(type)[index] : nearest(Number(value))));
      ranges.set(type, found.sort((a, b) => a - b));
      change();
    });
  }

  return {
    // Open or close the sheet. The viewer draws it the next time that it draws.
    open(visible) {
      on = visible;
      controls.hidden = !visible;
      get("cut").hidden = visible;
      viewer.sheet = null;
    },
  };
}
