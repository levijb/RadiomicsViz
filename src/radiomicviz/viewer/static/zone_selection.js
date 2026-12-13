"use strict";

function createZoneSelection(canvas) {
  const panel = document.getElementById("zone-selection");
  const chooser = document.getElementById("zone-chooser");
  const modality = document.getElementById("zone-modality");
  const tableField = document.getElementById("zone-table-field");
  const tableChoice = document.getElementById("zone-table");
  const message = document.getElementById("zone-message");
  const historicalQc = document.getElementById("zone-historical-qc");
  const output = document.getElementById("zone-result");
  let layer = null, generation = 0, currentLabel = null;
  let pressed = null;

  function clear(text = "") {
    generation++;
    currentLabel = null;
    chooser.value = "";
    message.textContent = text;
    historicalQc.hidden = true;
    historicalQc.textContent = "";
    output.replaceChildren();
  }

  function showTables(choices = [], selected = "") {
    const prompt = new Option("Choose a table", "");
    prompt.disabled = true;
    tableChoice.replaceChildren(prompt, ...choices.map(({id, name}) => new Option(name, id)));
    tableChoice.value = choices.some(table => table.id === selected) ? selected : "";
    tableField.hidden = choices.length < 2;
  }

  function row(table, name, value, field) {
    const tr = table.insertRow();
    const th = document.createElement("th");
    th.scope = "row";
    th.textContent = name;
    tr.append(th);
    const td = tr.insertCell();
    td.dataset.field = field;
    td.textContent = value;
  }

  function statusLabel(status) {
    const display = {blocked: "Blocked", complete: "Complete", skipped: "Skipped", failed: "Failed",
      complete_with_failures: "Complete with failures"};
    return Object.hasOwn(display, status) ? display[status] : status;
  }

  function render(selection) {
    const table = document.createElement("table");
    table.className = "grid";
    const keys = {subject_id: "Subject", session_id: "Session", region_id: "ROI",
      method: "Method", variant: "Variant", zone_id: "Zone ID", modality: "Modality"};
    for (const [field, title] of Object.entries(keys)) row(table, title, selection.identity[field], field);
    if (Object.hasOwn(selection.identity, "source_frame")) {
      row(table, "Source frame (0-based)", selection.identity.source_frame, "source_frame");
    }
    if (selection.table) {
      row(table, "Recorded table", selection.table.name, "table");
      if (selection.table.fingerprint_state === "unavailable" && selection.table.export_fingerprint) {
        row(table, "Table producer identity", "Unverified (exported snapshot)", "table_producer_identity");
        row(table, "Table export SHA-256", selection.table.export_fingerprint.sha256, "table_export_sha256");
      }
    }
    row(table, "Mask label", selection.label, "label");
    row(table, "Zone name", selection.name, "name");
    row(table, "Recorded status", statusLabel(selection.status), "status");
    row(table, "Recorded reason", selection.reason, "reason");
    for (const measurement of selection.measurements) row(table, measurement.feature, measurement.value, measurement.feature);
    output.append(table);
    chooser.value = String(selection.label);
  }

  async function pick(label, table = "") {
    clear();
    if (!table) showTables();
    if (!layer) return;
    if (!Number.isSafeInteger(label)) {
      message.textContent = "No label voxel at this location.";
      return;
    }
    currentLabel = label;
    const version = generation;
    message.textContent = "Reading recorded row…";
    const query = new URLSearchParams({label: String(label), modality: modality.value});
    if (table) query.set("table", table);
    if (layer.source) {
      query.set("background", layer.source.id);
      query.set("source_frame", String(layer.source.frame));
      query.set("source_revision", layer.source.revision);
    }
    try {
      const response = await viewerFetch(layer.url + "?" + query);
      const data = await response.json();
      if (version !== generation) return;
      showTables(data.tables, data.table?.id);
      if (!response.ok) {
        message.textContent = data.message;
        if (data.historical_qc) {
          const qc = data.historical_qc;
          historicalQc.textContent = ["Historical recorded status", statusLabel(qc.status), qc.reason]
            .filter(Boolean).join(" · ");
          historicalQc.hidden = false;
        }
        if (tableField.hidden) currentLabel = null;
        return;
      }
      message.textContent = "";
      render(data);
    } catch (error) {
      if (version === generation) {
        clear("Could not read the recorded row.");
        showTables();
      }
    }
  }

  function pickVoxel(label) {
    pick(label, label === currentLabel && !tableField.hidden ? tableChoice.value : "");
  }

  canvas.addEventListener("pointerdown", (event) => {
    pressed = null;
    if (!layer || event.button !== 0) return;
    // The viewer can move the canvas when the readout updates on mousedown.
    // Capture the voxel before that layout change and commit only on click.
    pressed = {layer, label: null};
    const rect = canvas.getBoundingClientRect();
    const x = (event.clientX - rect.left) * canvas.width / rect.width;
    const y = (event.clientY - rect.top) * canvas.height / rect.height;
    const fraction = layer.viewer.canvasPos2frac([x, y]);
    if (!Array.from(fraction).every(value => value >= 0 && value <= 1)) return;
    const mm = layer.viewer.frac2mm(fraction, 0, true);
    const volume = layer.volume;
    const vox = Array.from(volume.mm2vox(mm));
    if (vox.every((value, i) => value >= 0 && value < volume.dimsRAS[i + 1])) {
      pressed.label = volume.getValue(...vox);
    }
  });
  canvas.addEventListener("click", () => {
    if (pressed?.layer === layer) pickVoxel(pressed.label);
    pressed = null;
  });
  chooser.addEventListener("change", () => {
    if (chooser.value) pickVoxel(Number(chooser.value));
    else {
      clear();
      showTables();
    }
  });
  modality.addEventListener("change", () => {
    if (currentLabel !== null) pick(currentLabel);
  });
  tableChoice.addEventListener("change", () => {
    if (currentLabel !== null && tableChoice.value) pick(currentLabel, tableChoice.value);
  });

  return {
    setLayer(next) {
      layer = next;
      panel.hidden = !layer;
      chooser.replaceChildren(new Option("None", ""));
      clear();
      showTables();
      if (!layer) return;
      const previous = modality.value;
      modality.replaceChildren(...layer.modalities.map(({id, name}) => new Option(name, id)));
      if (layer.modalities.some(option => option.id === previous)) modality.value = previous;
      else if (layer.modalities.some(option => option.id === "T1")) modality.value = "T1";
      const counts = new Map();
      for (const binding of layer.bindings) counts.set(binding.label, (counts.get(binding.label) || 0) + 1);
      for (const {label, name, zone_id} of layer.bindings) {
        if (counts.get(label) === 1) chooser.add(new Option(name + " (zone " + zone_id + ")", label));
      }
    },
  };
}
