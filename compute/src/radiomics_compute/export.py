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
            if None in identity or identity in rows:
                raise ValueError(f"Missing or duplicate row key in {path.name}: {identity}.")
            rows[identity] = row
    return rows


def _identity(record):
    if isinstance(record, dict):
        digest, size = record.get("sha256"), record.get("size_bytes")
        if isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest) and type(size) is int and size > 0:
            return {"sha256": digest, "size_bytes": size}
    return None


def _record(path, stage, key, variant):
    if not path.is_file():
        return {}
    data = _json(path)
    if (data.get("stage"), data.get("unit_key"), data.get("variant")) != (stage, key, variant):
        raise ValueError(f"Completion does not identify its expected {stage} unit: {path}.")
    return data


class _Bundle:
    def __init__(self, staging, plan, variant):
        self.staging = staging
        self.plan = plan
        self.variant = variant
        self.source_root = Path(_json(plan.manifest_path.with_name("run_metadata.json"))["data_root"]).resolve()
        self.manifest_rows = _csv(plan.manifest_path, (*ZONE_KEY[:3], "modality"))
        self.claims = defaultdict(list)
        self.protocol = None

    def copy(self, source, relative, expected=None):
        target = self.staging / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            shutil.copyfile(source, target)
        if expected and not fingerprint_matches(expected, target):
            raise ValueError(f"Staged bytes disagree with the producer fingerprint for {relative}.")
        return {"sha256": sha256_file(target), "size_bytes": target.stat().st_size}

    def native(self, artifact, source, recorded=None):
        relative = "native/" + source.relative_to(self.plan.output_root).as_posix()
        artifact["path"] = relative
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
            artifact["export_fingerprint"] = self.copy(source, relative, expected)
            if expected is None:
                artifact["fingerprint_state"] = "unavailable"
        return artifact

    def completion(self, path, stage, key):
        if not path.resolve().is_relative_to(self.plan.output_root):
            raise ValueError(f"Completion resolves outside the run: {path.name}.")
        record = _record(path, stage, key, self.variant)
        if record:
            info = {field: record["protocol_" + field] for field in ("id", "version", "sha256")}
            if self.protocol is not None and self.protocol != info:
                raise ValueError("Native completion records declare different protocols.")
            self.protocol = info
        return record

    def claim(self, source, origin, record):
        if identity := _identity(record):
            claim = {"record": origin, **identity}
            if claim not in self.claims[source]:
                self.claims[source].append(claim)

    def file_artifact(self, unit, source, role, aid, included):
        resolved = source.resolve()
        materialized = self.plan.output_root / "materialized_regions"
        if role == "mask" and included and resolved.is_relative_to(materialized):
            locator = {"path": "native/" + resolved.relative_to(self.plan.output_root).as_posix()}
        else:
            if not resolved.is_relative_to(self.source_root):
                boundary = ("ROI must resolve under data_root or output_root/materialized_regions"
                            if role == "mask" else "source must resolve under data_root")
                raise ValueError(f"{aid}: {boundary}.")
            relative = resolved.relative_to(self.source_root).as_posix()
            locator = {"path": "sources/" + relative} if included else {
                "external": {"root": "study", "path": relative}
            }
        artifact = {"id": aid, "role": role, "space": self.space(unit), "frames": 1, **locator}
        claims = self.claims[source]
        identities = {(claim["sha256"], claim["size_bytes"]) for claim in claims}
        expected = _identity(claims[0]) if len(identities) == 1 else None
        artifact["producer_claims"] = claims
        if expected:
            artifact["producer_fingerprint"] = expected
        else:
            artifact["fingerprint_state"] = "conflict" if identities else "unavailable"
        if included:
            if expected is None:
                raise ValueError(f"{aid}: producer fingerprint {artifact['fingerprint_state']} ({claims}).")
            if not fingerprint_matches(expected, source):
                raise ValueError(f"{aid}: source missing or disagrees with its producer fingerprint ({claims}).")
            self.copy(source, artifact["path"], expected)
        return artifact

    def gather(self, units):
        first = units[0]
        root = first.output_dir(self.plan.output_root, self.variant).parents[3]
        habitats = root / "habitats"
        habitat_path = habitats / "reference" / self.variant / "completion.json"
        key = "__".join((first.subject_id, first.session_id, first.region_id))
        habitat = self.completion(habitat_path, "habitats", key)
        if habitat:
            self.claim(first.mask_path, self.origin(habitat_path), habitat.get("input_mask"))
        layers = []
        for unit in units:
            modality = unit.modality
            whole_path = unit.output_dir(self.plan.output_root, self.variant) / "completion.json"
            vox_path = root / "radiomics" / "voxelwise" / self.variant / modality / "completion.json"
            whole = self.completion(whole_path, "whole", unit.unit_key)
            vox = self.completion(vox_path, "voxelwise", unit.unit_key)
            self.claim(unit.image_path, "manifest", {"sha256": unit.image_sha256, "size_bytes": unit.image_size_bytes})
            self.claim(unit.mask_path, "manifest", {"sha256": unit.mask_sha256, "size_bytes": unit.mask_size_bytes})
            for path, record in ((whole_path, whole), (vox_path, vox)):
                if record:
                    self.claim(unit.image_path, self.origin(path), record.get("input_image"))
                    self.claim(unit.mask_path, self.origin(path), record.get("input_mask"))
            for method in habitat.get("outputs", {}):
                if not SAFE_ID_PATTERN.fullmatch(method) or method in {".", ".."}:
                    raise ValueError(f"Invalid native habitat method: {method!r}.")
                path = root / "habitat_features" / method / self.variant / modality / "completion.json"
                features = self.completion(path, "habitat-features", "__".join((key, method, modality)))
                if features and fingerprint_matches(features.get("habitat_completion"), habitat_path):
                    self.claim(unit.image_path, self.origin(path), features.get("input_image"))
            upstream = habitat.get("input_voxelwise_completions", {}).get(modality)
            if fingerprint_matches(upstream, vox_path):
                origin = self.origin(habitat_path) + " -> " + self.origin(vox_path)
                self.claim(unit.image_path, origin, vox.get("input_image"))
            for name in vox.get("map_names", []):
                if not SAFE_ID_PATTERN.fullmatch(name) or name in {".", ".."}:
                    raise ValueError(f"Invalid native feature map name: {name!r}.")
                fields = {"id": f"{modality}.{name}", "role": "map", "name": f"{modality} · {name}",
                          "source": modality, "space": self.space(unit), "frames": 1, "feature": name,
                          "modality": modality, "variant": self.variant, "stage": "voxelwise"}
                layers.append(self.native(fields, vox_path.parent / f"{name}.nrrd",
                                          vox.get("outputs", {}).get(name, {})))
        return habitats, habitat, layers

    def origin(self, path):
        return path.relative_to(self.plan.output_root).as_posix()

    def space(self, unit):
        key = (unit.subject_id, unit.session_id, unit.region_id, unit.modality)
        return self.manifest_rows[key].get("space_id") or "native"

    def zones(self, key, habitats, habitat, sources, space, index_rows, table_rows):
        layers, selectors = [], []
        methods = defaultdict(list)
        for identity, row in index_rows.items():
            if identity[:3] == key and row.get("mask_label_value") and row["zone_id"] != "not_applicable":
                methods[row["method"]].append(row)
        for method, rows in methods.items():
            if not SAFE_ID_PATTERN.fullmatch(method) or method in {".", ".."}:
                raise ValueError(f"Invalid native habitat method: {method!r}.")
            common = {"role": "labels", "sources": sources, "space": space, "frames": 1,
                      "method": method, "variant": self.variant, "stage": "habitats",
                      "labels": {row["mask_label_value"]: row["zone_name"] for row in rows},
                      "zone_bindings": [{"mask_label_value": int(row["mask_label_value"]), "zone_id": row["zone_id"]}
                                        for row in rows]}
            if len(common["labels"]) != len(rows):
                raise ValueError(f"Duplicate recorded labels for {key} / {method}.")
            for grid, filename, records in (("cropped", "mask.nii.gz", "outputs"),
                                             ("source grid", "mask_source_grid.nii.gz", "source_grid_outputs")):
                lid = method if grid == "cropped" else method + ".source-grid"
                layer = self.native({**common, "id": lid, "name": f"{method} ({grid})"},
                                    habitats / method / self.variant / filename,
                                    habitat.get(records, {}).get(method, {}))
                layers.append(layer)
                if not layer.get("export_observation"):
                    declared = {row["zone_id"] for row in rows}
                    for identity in table_rows:
                        if identity[:5] == (*key, method, self.variant) and identity[5] in declared:
                            selectors.append({"table": "habitat-features", "source": lid, "key": list(identity)})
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
    if output.resolve().is_relative_to(plan.output_root):
        raise ValueError("Bundle destination must be outside the producing run.")
    with tempfile.TemporaryDirectory(prefix=f".{output.name}-", dir=output.parent) as staging:
        bundle = _Bundle(Path(staging), plan, variant)
        if output.resolve().is_relative_to(bundle.source_root):
            raise ValueError("Bundle destination must be outside the source tree.")
        tables = plan.output_root / "tables"
        whole_table = tables / "whole" / variant / "whole_region.csv"
        habitat_table = tables / "habitats" / variant / "habitat_index.csv"
        feature_table = tables / "habitat_features" / variant / "habitat_features.csv"
        index_rows = _csv(habitat_table, (*ZONE_KEY[:3], "method", "variant", "zone_id"))
        table_rows = _csv(feature_table, ZONE_KEY)
        artifacts = [
            bundle.native({"id": "whole", "role": "table", "name": "Whole ROI",
                           "row_key": [*ZONE_KEY[:3], "variant", "modality"]}, whole_table),
            bundle.native({"id": "habitat-features", "role": "table", "name": "Habitat features",
                           "row_key": list(ZONE_KEY)}, feature_table),
        ]
        records = {key: bundle.gather(units) for key, units in grouped.items()}
        regions = []
        for key, units in grouped.items():
            habitats, habitat, maps = records[key]
            layers = [{**bundle.file_artifact(unit, unit.image_path, "image", unit.modality,
                                               unit.modality in include_source), "modality": unit.modality}
                      for unit in units]
            sources = [unit.modality for unit in units]
            first = units[0]
            layers.append({**bundle.file_artifact(first, first.mask_path, "mask", "roi", True),
                           "name": "ROI", "sources": sources})
            zones, selectors = bundle.zones(key, habitats, habitat, sources, bundle.space(first), index_rows, table_rows)
            if habitat:
                relative = "reports/" + "/".join(key) + "/habitats.json"
                report = bundle.staging / relative
                report.parent.mkdir(parents=True, exist_ok=True)
                fields = ("status", "reference_status", "protocol_id", "protocol_version", "scientific_config_sha256", "qc")
                report.write_text(json.dumps({field: habitat[field] for field in fields}, indent=2) + "\n", encoding="utf-8")
                layers.append({"id": "habitat-qc", "role": "recorded_qc", "name": "Habitat QC", "path": relative})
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
