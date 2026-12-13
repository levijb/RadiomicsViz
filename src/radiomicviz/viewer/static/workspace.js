"use strict";

(() => {
  const sidebar = document.getElementById("results-sidebar");
  const toggle = document.getElementById("results-sidebar-toggle");
  toggle.addEventListener("click", () => {
    sidebar.hidden = !sidebar.hidden;
    const label = sidebar.hidden ? "Show sidebar" : "Hide sidebar";
    toggle.setAttribute("aria-expanded", String(!sidebar.hidden));
    toggle.setAttribute("aria-label", label);
    toggle.title = label;
    toggle.textContent = sidebar.hidden ? "›" : "‹";
  });
})();

function bindWorkspaceControls(viewer) {
  const get = id => document.getElementById(id);
  const multi = get("results-multi"), render3d = get("results-3d"), zoom = get("results-zoom");

  function setViewMode(is3D) {
    multi.setAttribute("aria-pressed", String(!is3D));
    render3d.setAttribute("aria-pressed", String(is3D));
    viewer.setSliceType(is3D ? viewer.sliceTypeRender : viewer.sliceTypeMultiplanar);
  }

  function applyZoom() {
    const scale = zoom.valueAsNumber;
    get("results-zoom-value").value = scale.toFixed(2) + "×";
    viewer.scene.pan2Dxyzmm[3] = scale;
    viewer.setScale(scale);
  }

  multi.addEventListener("click", () => setViewMode(false));
  render3d.addEventListener("click", () => setViewMode(true));
  get("results-crosshairs").addEventListener("change", event => {
    viewer.setCrosshairWidth(event.target.checked ? 0.5 : 0);
  });
  zoom.addEventListener("input", applyZoom);
  get("results-zoom-out").addEventListener("click", () => { zoom.stepDown(2); applyZoom(); });
  get("results-zoom-in").addEventListener("click", () => { zoom.stepUp(2); applyZoom(); });
  setViewMode(false);
}
