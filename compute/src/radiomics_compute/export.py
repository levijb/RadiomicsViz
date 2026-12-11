"""Publish native producer records as a read-only results v1 bundle."""

from __future__ import annotations

import csv
import json
import re
import shutil
import tempfile
from collections import defaultdict
from pathlib import Path

from . import __version__
from ._integrity import fingerprint_matches, sha256_file
from .config._common import SAFE_ID_PATTERN
from .whole.plan import load_whole_plan

ZONE_KEY = ("subject_id", "session_id", "region_id", "method", "variant", "zone_id", "modality")
WHOLE_KEY = (*ZONE_KEY[:3], "variant", "modality")


def _json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _csv(path, key):
    if not path.is_file():
        return {}
    rows = {}
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        if any((reader.fieldnames or []).count(name) != 1 for name in key):
            raise ValueError(f"Missing or repeated key column in {path.name}.")
        for row in reader:
            identity = tuple(row[name] for name in key)
            if any(not value for value in identity) or identity in rows:
                raise ValueError(f"Missing or duplicate row key in {path.name}: {identity}.")
            rows[identity] = row
    return rows


def _identity(record, *, size_required=True):
    if isinstance(record, dict):
        digest, size = record.get("sha256"), record.get("size_bytes")
        if isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest):
            if type(size) is int and size > 0:
                return {"sha256": digest, "size_bytes": size}
            if not size_required and size in (None, 0):
                return {"sha256": digest}
    return None


def _record(path, stage, key, variant):
    if not path.is_file():
        return {}
    data = _json(path)
    if (data.get("stage"), data.get("unit_key"), data.get("variant")) != (stage, key, variant):
        raise ValueError(f"Completion does not identify its expected {stage} unit: {path}.")
    return data


def _file_state(source, expected):
    if not source.is_file():
        return "missing"
    try:
        size = source.stat().st_size
        if size == expected.get("size_bytes", size) and sha256_file(source) == expected["sha256"]:
            return "present"
    except OSError:
        return "unreadable"
    return "integrity mismatch"


def _same_produced_row(produced, snapshot, record):
    if produced is None:
        return False
    for field in ("image", "mask"):
        inputs = record.get("input_" + field)
        if isinstance(inputs, dict) and "path" in inputs and inputs["path"] != produced.get(field + "_path"):
            return False
    # Cohort assembly can add empty columns absent from a per-unit CSV.
    return ({name: value for name, value in produced.items() if value} ==
            {name: value for name, value in snapshot.items() if value})


class _Bundle:
    def __init__(self, staging, plan, variant, source_root, mask_root):
        self.staging = staging
        self.plan = plan
        self.variant = variant
        self.source_root = source_root
        self.mask_root = mask_root
        self.manifest_rows = _csv(plan.manifest_path, (*ZONE_KEY[:3], "modality"))
        self.claims = defaultdict(list)
        self.issues = defaultdict(list)
        self.protocol = None

    def copy(self, source, relative, expected=None):
        target = self.staging / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            shutil.copyfile(source, target)
        if expected and _file_state(target, expected) != "present":
            raise ValueError(f"Staged bytes disagree with the producer fingerprint for {relative}.")
        return {"sha256": sha256_file(target), "size_bytes": target.stat().st_size}

    def native(self, artifact, source, recorded=None):
        relative = "native/" + source.relative_to(self.plan.output_root).as_posix()
        if not source.resolve().is_relative_to(self.plan.output_root):
            raise ValueError(f"Native artifact resolves outside the run: {relative}.")
        expected = _identity(recorded)
        if expected:
            artifact["producer_fingerprint"] = expected
        if not source.is_file():
            artifact["export_observation"] = "not recorded"
        elif recorded is not None and (expected is None or not fingerprint_matches(expected, source)):
            artifact["export_observation"] = "producer integrity mismatch"
        else:
            try:
                artifact["export_fingerprint"] = self.copy(source, relative, expected)
            except (OSError, ValueError):
                (self.staging / relative).unlink(missing_ok=True)
                artifact["export_observation"] = "producer integrity mismatch" if expected else "recorded artifact unreadable"
            else:
                artifact["path"] = relative
                if expected is None:
                    artifact["fingerprint_state"] = "unavailable"
        return artifact

    def cohort(self, aid, name, source, key):
        artifact = self.native({"id": aid, "role": "table", "name": name, "row_key": list(key)}, source)
        if "path" not in artifact:
            return artifact, {}
        snapshot = self.staging / artifact["path"]
        try:
            return artifact, _csv(snapshot, key)
        except (OSError, ValueError, csv.Error):
            snapshot.unlink()
            for field in ("path", "export_fingerprint", "fingerprint_state"):
                artifact.pop(field)
            artifact["export_observation"] = "recorded table invalid"
            return artifact, {}

    def completion(self, path, stage, key, *, modality=None):
        if not path.resolve().is_relative_to(self.plan.output_root):
            raise ValueError(f"Completion resolves outside the run: {path.name}.")
        record = _record(path, stage, key, self.variant)
        if record:
            if modality is not None and record.get("modality", modality) != modality:
                raise ValueError(f"Completion does not identify its expected {modality} modality: {path}.")
            info = {field: record["protocol_" + field] for field in ("id", "version", "sha256")}
            if self.protocol is not None and self.protocol != info:
                raise ValueError("Native completion records declare different protocols.")
            self.protocol = info
        return record

    def claim(self, source, origin, record, *, size_required=False):
        if identity := _identity(record, size_required=size_required):
            claim = {"record": origin, **identity}
            if claim not in self.claims[source]:
                self.claims[source].append(claim)

    def file_artifact(self, unit, source, role, aid, included):
        resolved = source.resolve()
        materialized = self.plan.output_root / "materialized_regions"
        if role == "mask" and included and resolved.is_relative_to(materialized):
            locator = {"path": "native/" + resolved.relative_to(self.plan.output_root).as_posix()}
        else:
            root = self.mask_root if role == "mask" else self.source_root
            separate_masks = role == "mask" and self.mask_root != self.source_root
            if not resolved.is_relative_to(root):
                root_name = "mask_root" if separate_masks else "data_root"
                boundary = (f"ROI must resolve under {root_name} or output_root/materialized_regions"
                            if role == "mask" else "source must resolve under data_root")
                raise ValueError(f"{aid}: {boundary}.")
            relative = resolved.relative_to(root).as_posix()
            namespace = "masks" if separate_masks else "sources"
            locator = {"path": f"{namespace}/{relative}"} if included else {
                "external": {"root": "study", "path": relative}
            }
        artifact = {"id": aid, "role": role, "space": self.space(unit), "frames": 1, **locator}
        claims = self.claims[source]
        digests = {claim["sha256"] for claim in claims}
        sizes = {claim["size_bytes"] for claim in claims if "size_bytes" in claim}
        expected = None
        if len(digests) == 1 and len(sizes) <= 1:
            expected = {"sha256": next(iter(digests))}
            if sizes:
                expected["size_bytes"] = next(iter(sizes))
        artifact["producer_claims"] = claims
        if self.issues[source]:
            artifact["producer_issues"] = self.issues[source]
        if expected:
            artifact["producer_fingerprint"] = expected
        else:
            artifact["fingerprint_state"] = "conflict" if claims else "unavailable"
        if included:
            if expected is None:
                raise ValueError(f"{aid}: producer fingerprint {artifact['fingerprint_state']} ({claims}).")
            state = _file_state(source, expected)
            if state != "present":
                raise ValueError(f"{aid}: source {state} or disagrees with its producer fingerprint ({claims}).")
            self.copy(source, artifact["path"], expected)
        elif expected and (state := _file_state(source, expected)) != "present":
            artifact["export_observation"] = f"source {state} at export"
        return artifact

    def recorded_rows(self, result, fingerprint, key):
        if not result.resolve().is_relative_to(self.plan.output_root):
            return {}
        if not fingerprint_matches(fingerprint, result):
            return {}
        try:
            return _csv(result, key)
        except (OSError, ValueError, csv.Error):
            return {}

    def whole_row_matches(self, path, record, key, cohort_row):
        if cohort_row is None or record.get("status") not in ("complete", "skipped"):
            return False
        rows = self.recorded_rows(path.with_name("whole_features.csv"),
                                  record.get("outputs", {}).get("whole_features"), WHOLE_KEY)
        return len(rows) == 1 and _same_produced_row(rows.get(key), cohort_row, record)

    def feature_diagnostics(self, root, unit, habitat_path, rows):
        """Attribute historical measurements and independently check their habitat."""
        methods = defaultdict(dict)
        for identity, row in rows.items():
            if identity[4] == self.variant and identity[6] == unit.modality:
                methods[identity[3]][identity] = row
        diagnostics = {}
        for method, candidates in methods.items():
            if not SAFE_ID_PATTERN.fullmatch(method) or method in {".", ".."}:
                raise ValueError(f"Invalid native habitat method: {method!r}.")
            path = root / "habitat_features" / method / self.variant / unit.modality / "completion.json"
            key = "__".join((unit.subject_id, unit.session_id, unit.region_id, method, unit.modality))
            record = self.completion(path, "habitat-features", key, modality=unit.modality)
            produced = {}
            if record.get("status") in ("complete", "complete_with_failures") and record.get("method") == method:
                produced = self.recorded_rows(path.with_name("features.csv"),
                                              record.get("outputs", {}).get("features"), ZONE_KEY)
            zone_records = record.get("zones")
            recorded_zones = ({str(zone.get("zone_id")): zone for zone in zone_records if isinstance(zone, dict)}
                              if isinstance(zone_records, list) else {})
            historical_habitat = record.get("habitat_completion")
            same_habitat = fingerprint_matches(historical_habitat, habitat_path)
            for identity, snapshot in candidates.items():
                zone = recorded_zones.get(identity[5], {})
                if (not _same_produced_row(produced.get(identity), snapshot, record)
                        or str(zone.get("label")) != snapshot.get("mask_label_value")
                        or zone.get("status") != snapshot.get("zone_status")
                        or zone.get("error", "") != snapshot.get("error", "")):
                    diagnostics[identity] = "unverified_feature_row"
                    continue
                # The source can be proven for the saved row even after its
                # habitat is replaced and the row can no longer be selected.
                self.claim(unit.image_path, self.origin(path), record.get("input_image"))
                if not same_habitat:
                    diagnostics[identity] = ("different_habitat" if _identity(historical_habitat)
                                             else "unverified_feature_row")
        return diagnostics

    def gather(self, units, whole_rows, feature_rows):
        first = units[0]
        root = first.output_dir(self.plan.output_root, self.variant).parents[3]
        habitats = root / "habitats"
        habitat_path = habitats / "reference" / self.variant / "completion.json"
        first_key = (first.subject_id, first.session_id, first.region_id)
        key = "__".join(first_key)
        habitat = self.completion(habitat_path, "habitats", key)
        if habitat:
            self.claim(first.mask_path, self.origin(habitat_path), habitat.get("input_mask"))
        links = habitat.get("input_voxelwise_completions")
        links = links if isinstance(links, dict) else {}
        layers, row_diagnostics = [], {}
        for unit in units:
            modality = unit.modality
            whole_path = unit.output_dir(self.plan.output_root, self.variant) / "completion.json"
            vox_path = root / "radiomics" / "voxelwise" / self.variant / modality / "completion.json"
            whole = self.completion(whole_path, "whole", unit.unit_key, modality=modality)
            paired = bool(habitat) and (modality in ("T1", "FLAIR") or modality in links)
            origin = self.origin(habitat_path) + " -> " + self.origin(vox_path)
            if paired and not (
                vox_path.resolve().is_relative_to(self.plan.output_root) and fingerprint_matches(links.get(modality), vox_path)
            ):
                self.issues[unit.image_path].append(
                    {"record": origin, "reason": "upstream voxelwise completion integrity mismatch"})
                vox = {}
            else:
                vox = self.completion(vox_path, "voxelwise", unit.unit_key, modality=modality)
            self.claim(unit.image_path, "manifest", {"sha256": unit.image_sha256, "size_bytes": unit.image_size_bytes})
            self.claim(unit.mask_path, "manifest", {"sha256": unit.mask_sha256, "size_bytes": unit.mask_size_bytes})
            whole_key = (*first_key, self.variant, modality)
            if self.whole_row_matches(whole_path, whole, whole_key, whole_rows.get(whole_key)):
                self.claim(unit.image_path, self.origin(whole_path), whole.get("input_image"))
                self.claim(unit.mask_path, self.origin(whole_path), whole.get("input_mask"))
            row_diagnostics.update(self.feature_diagnostics(root, unit, habitat_path, feature_rows))
            voxel_layers = []
            for name in vox.get("map_names", []):
                if not SAFE_ID_PATTERN.fullmatch(name) or name in {".", ".."}:
                    raise ValueError(f"Invalid native feature map name: {name!r}.")
                fields = {"id": f"{modality}.{name}", "role": "map", "name": f"{modality} · {name}",
                          "source": modality, "space": self.space(unit), "frames": 1, "feature": name,
                          "modality": modality, "variant": self.variant, "stage": "voxelwise"}
                voxel_layers.append(self.native(fields, vox_path.parent / f"{name}.nrrd",
                                                vox.get("outputs", {}).get(name, {})))
            layers.extend(voxel_layers)
            # A paired run authenticates the upstream completion. For a
            # standalone voxelwise run, require a map verified and copied above.
            status = vox.get("status")
            linked_result = paired and status in ("complete", "skipped")
            published_map = status == "complete" and any("path" in item for item in voxel_layers)
            if linked_result or published_map:
                claim_origin = origin if paired else self.origin(vox_path)
                self.claim(unit.image_path, claim_origin, vox.get("input_image"))
                self.claim(unit.mask_path, claim_origin, vox.get("input_mask"))
        return habitats, habitat, layers, row_diagnostics

    def origin(self, path):
        return path.relative_to(self.plan.output_root).as_posix()

    def space(self, unit):
        key = (unit.subject_id, unit.session_id, unit.region_id, unit.modality)
        return self.manifest_rows[key].get("space_id") or "native"

    def zones(self, key, habitats, habitat, sources, space, table_rows, row_diagnostics):
        layers, selectors = [], []
        methods = defaultdict(list)
        for row in habitat.get("rows", []):
            if row.get("mask_label_value") and row["zone_id"] != "not_applicable":
                methods[row["method"]].append(row)
        for method, rows in methods.items():
            if not SAFE_ID_PATTERN.fullmatch(method) or method in {".", ".."}:
                raise ValueError(f"Invalid native habitat method: {method!r}.")
            common = {"role": "labels", "sources": sources, "space": space, "frames": 1,
                      "method": method, "variant": self.variant, "stage": "habitats",
                      "labels": {str(row["mask_label_value"]): row["zone_name"] for row in rows},
                      "zone_bindings": [{"mask_label_value": int(row["mask_label_value"]), "zone_id": str(row["zone_id"])}
                                        for row in rows]}
            if len(common["labels"]) != len(rows):
                raise ValueError(f"Duplicate recorded labels for {key} / {method}.")
            mask_dir = habitats / method
            if method != "geometric_1mm":
                mask_dir /= self.variant
            for grid, filename, records in (("cropped", "mask.nii.gz", "outputs"),
                                             ("source grid", "mask_source_grid.nii.gz", "source_grid_outputs")):
                lid = method if grid == "cropped" else method + ".source-grid"
                layer = self.native({**common, "id": lid, "name": f"{method} ({grid})"},
                                    mask_dir / filename,
                                    habitat.get(records, {}).get(method, {}))
                layers.append(layer)
                if not layer.get("export_observation"):
                    labels = {str(row["zone_id"]): str(row["mask_label_value"]) for row in rows}
                    issues = []
                    for identity, row in table_rows.items():
                        if identity[:5] != (*key, method, self.variant) or identity[5] not in labels:
                            continue
                        reason = row_diagnostics.get(identity)
                        if (reason is None and identity[6] in sources
                                and labels[identity[5]] == row.get("mask_label_value")):
                            selectors.append({"table": "habitat-features", "source": lid, "key": list(identity)})
                        else:
                            issue = {"zone_id": identity[5], "modality": identity[6],
                                     "reason": reason or "unverified_feature_row"}
                            if reason == "different_habitat":
                                issue["recorded_status"] = row.get("zone_status") or "not recorded"
                                issue["recorded_reason"] = row.get("error") or ""
                            issues.append(issue)
                    if issues:
                        layer["row_diagnostics"] = issues
        return layers, selectors


def export_results(manifest, output, *, include_source=(), variant="b32"):
    if not SAFE_ID_PATTERN.fullmatch(variant) or variant in {".", ".."}:
        raise ValueError("Invalid variant identifier.")
    output = Path(output).absolute()
    if output.exists() or output.is_symlink():
        raise ValueError(f"Bundle destination already exists: {output}.")
    plan = load_whole_plan(manifest, verify_inputs=False)
    grouped = defaultdict(list)
    for unit in plan.units:
        grouped[unit.subject_id, unit.session_id, unit.region_id].append(unit)
    unknown = set(include_source) - {unit.modality for unit in plan.units}
    if unknown:
        raise ValueError("Unknown source modality: " + ", ".join(sorted(unknown)))
    resolved_output = output.resolve()
    if resolved_output.is_relative_to(plan.output_root):
        raise ValueError("Bundle destination must be outside the producing run.")
    metadata = _json(plan.manifest_path.with_name("run_metadata.json"))
    source_root = Path(metadata["data_root"]).resolve()
    mask_root = Path(metadata.get("mask_root", metadata["data_root"])).resolve()
    if resolved_output.is_relative_to(source_root):
        raise ValueError("Bundle destination must be outside the source tree.")
    if resolved_output.is_relative_to(mask_root):
        raise ValueError("Bundle destination must be outside mask_root.")
    with tempfile.TemporaryDirectory(prefix=f".{output.name}-", dir=output.parent) as staging:
        bundle = _Bundle(Path(staging), plan, variant, source_root, mask_root)
        tables = plan.output_root / "tables"
        whole_table = tables / "whole" / variant / "whole_region.csv"
        habitat_table = tables / "habitats" / variant / "habitat_index.csv"
        feature_table = tables / "habitat_features" / variant / "habitat_features.csv"
        whole, whole_rows = bundle.cohort("whole", "Whole ROI", whole_table, WHOLE_KEY)
        habitat_index, _ = bundle.cohort("habitat-index", "Habitat index", habitat_table, ZONE_KEY[:-1])
        features, table_rows = bundle.cohort("habitat-features", "Habitat features", feature_table, ZONE_KEY)
        artifacts = [whole, habitat_index, features]
        regional_rows = defaultdict(dict)
        for identity, row in table_rows.items():
            regional_rows[identity[:3]][identity] = row
        records = {key: bundle.gather(units, whole_rows, regional_rows[key]) for key, units in grouped.items()}
        regions = []
        for key, units in grouped.items():
            habitats, habitat, maps, diagnostics = records[key]
            layers = [{**bundle.file_artifact(unit, unit.image_path, "image", unit.modality,
                                               unit.modality in include_source), "modality": unit.modality}
                      for unit in units]
            sources = [unit.modality for unit in units]
            first = units[0]
            layers.append({**bundle.file_artifact(first, first.mask_path, "mask", "roi", True),
                           "name": "ROI", "sources": sources})
            zones, selectors = bundle.zones(key, habitats, habitat, sources, bundle.space(first),
                                            regional_rows[key], diagnostics)
            if habitat:
                relative = "reports/" + "/".join(key) + "/habitats.json"
                report = bundle.staging / relative
                report.parent.mkdir(parents=True, exist_ok=True)
                fields = ("status", "reference_status", "protocol_id", "protocol_version", "scientific_config_sha256", "qc")
                report.write_text(json.dumps({field: habitat[field] for field in fields}, indent=2) + "\n", encoding="utf-8")
                layers.append({"id": "habitat-qc", "role": "recorded_qc", "name": "Habitat QC", "path": relative,
                               "fingerprint_state": "unavailable", "export_fingerprint": {
                                   "sha256": sha256_file(report), "size_bytes": report.stat().st_size,
                               }})
            regions.append({"subject": key[0], "session": key[1], "roi": key[2],
                            "artifacts": [*layers, *zones, *maps], "table_rows": selectors})
        if bundle.protocol is None:
            raise ValueError("No native completion establishes the run protocol.")
        summary = tables / "habitat_features" / variant / "summary" / "habitat_feature_summary.md"
        if summary.is_file():
            artifacts.append(bundle.native({"id": "habitat-summary", "role": "summary", "name": "Habitat summary"}, summary))
        document = {"format": "radiomics-results", "version": 1, "run": {
            "id": plan.manifest_sha256[:16], "producer": "radiomics-compute", "producer_version": __version__,
            "protocol": bundle.protocol, "manifest_sha256": plan.manifest_sha256, "variant": variant,
        }, "artifacts": artifacts, "regions": regions}
        (bundle.staging / "results.json").write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        if output.exists() or output.is_symlink():
            raise ValueError(f"Bundle destination already exists: {output}.")
        bundle.staging.rename(output)
    return output
