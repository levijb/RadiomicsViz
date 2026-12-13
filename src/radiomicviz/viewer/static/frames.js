"use strict";

function createFrameNavigation(nv, onFrame, worldFor3D = false) {
  const element = document.getElementById("frame-controls");
  const sliderControls = document.getElementById("frame-slider-controls");
  const slider = document.getElementById("frame-index");
  const position = document.getElementById("frame-position");
  const go = document.getElementById("world-go");
  const coordinates = ["r", "a", "s"].map(axis => document.getElementById("world-" + axis));
  let driver;
  slider.addEventListener("input", onFrame);
  go.addEventListener("click", () => {
    if (!nv.volumes.length || coordinates.some(input => !input.value || !input.validity.valid)) return;
    const location = nv.mm2frac(coordinates.map(input => input.valueAsNumber), 0, true);
    if (Array.from(location).slice(0, 3).some(value => value < 0 || value > 1)) return;
    nv.scene.crosshairPos = location;
    nv.drawScene();
    nv.createOnLocationChange();
  });
  return {
    choose(layer) {
      if (driver?.id !== layer?.id || driver?.revision !== layer?.revision) slider.value = "0";
      driver = layer;
      slider.max = String((driver?.frames || 1) - 1);
      element.hidden = !driver?.sequence && !worldFor3D;
      sliderControls.hidden = !driver?.sequence;
      return Number(slider.value);
    },
    display(frame) {
      const time = driver?.time;
      const timing = time ? " · " + Number((time.origin + frame * time.step).toPrecision(8)) + " " + time.unit : "";
      position.textContent = driver?.sequence ? (frame + 1) + " / " + driver.frames + timing : "";
      go.disabled = false;
    },
    pending() {
      position.textContent = "Loading frame " + (Number(slider.value) + 1);
      go.disabled = true;
    },
    failed() {
      position.textContent = "Frame " + (Number(slider.value) + 1) + " unavailable";
    },
  };
}

function createFrameRenderer(nv, names, readout) {
  const colors = {image: "gray", mask: "red", labels: "warm", map: "viridis"};
  let generation = 0;
  let active = new Map();
  let backgroundId;
  return {
    next() {
      const ticket = ++generation;
      return {
        current: () => ticket === generation,
        async load(layer, url, background) {
          if (ticket !== generation) return null;
          const key = url + "|overlay=" + background;
          if (active.has(key)) return active.get(key);
          let response;
          for (let attempt = 0; attempt < 6 && ticket === generation; attempt++) {
            response = await viewerFetch(url);
            if (response.ok) break;
            const error = await response.json();
            if (error.error !== "frame_busy" || attempt === 5) throw new Error(error.message);
            await new Promise(resolve => setTimeout(resolve, 40 * (attempt + 1)));
          }
          if (ticket !== generation) return null;
          const bytes = await response.arrayBuffer();
          if (ticket !== generation) return null;
          const role = layer.role || layer.kind;
          const discrete = role === "mask" || role === "labels";
          const volume = await niivue.NVImage.loadFromUrl({url: bytes, name: "volume.nii",
            colormap: colors[role], opacity: background ? 0.65 : 1,
            colorbarVisible: false, ignoreZeroVoxels: discrete});
          if (discrete) {
            volume.cal_min = 0.5;
            volume.cal_max = Math.max(1, volume.global_max);
          }
          return {key, volume, name: layer.title || layer.name, id: layer.id};
        },
        commit(layers) {
          if (ticket !== generation) return false;
          const world = nv.volumes.length && layers[0]?.id === backgroundId
            ? nv.frac2mm(nv.scene.crosshairPos, 0, true) : null;
          if (layers[0]?.volume !== nv.volumes[0]) {
            for (const volume of nv.volumes.slice().reverse()) nv.removeVolume(volume);
          } else {
            // Keep the reference volume and the unchanged prefix of its overlay stack.
            const firstChanged = nv.volumes.findIndex((volume, i) => volume !== layers[i]?.volume);
            if (firstChanged >= 0) {
              for (const volume of nv.volumes.slice(firstChanged).reverse()) nv.removeVolume(volume);
            }
          }
          active = new Map(layers.map(layer => [layer.key, layer]));
          backgroundId = layers[0]?.id;
          names.clear();
          for (const layer of layers) names.set(layer.volume.id, layer.name);
          for (const layer of layers.slice(nv.volumes.length)) nv.addVolume(layer.volume);
          if (world) {
            const fraction = nv.mm2frac(world, 0, true);
            if (Array.from(fraction).slice(0, 3).every(value => value >= 0 && value <= 1)) {
              nv.scene.crosshairPos = fraction;
            }
          }
          nv.drawScene();
          if (layers.length) nv.createOnLocationChange();
          else readout.textContent = "";
          return true;
        },
      };
    },
  };
}
