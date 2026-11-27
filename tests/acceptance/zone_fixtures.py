"""Generate two 3D result trees with deliberately competing scientific rows."""

import hashlib
import json
import random
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from fixtures import write_csv, write_json, write_volume

KEY = ("sub-001", "ses-01", "lesion_001")
KEY_COLUMNS = ("subject_id", "session_id", "region_id", "method", "variant", "zone_id", "modality")
FEATURE = "original_firstorder_Mean"
BLOCKED = "FLAIR source failed the recorded site QC limit."
PRIMARY_TABLE = "Primary measurements"
ALTERNATE_TABLE = "Alternate measurements"
SHORT_ID_REASON = " Subject ID: {subject}. T1 failed 1 QC check at limit 1.0."
RAS_DIRECTION = (-1, 0, 0, 0, -1, 0, 0, 0, 1)


def image_files(root):
    values = np.indices((9, 9, 9)).sum(axis=0).astype(np.int16)
    images = {name: write_volume(root / f"{name}.nii.gz", values + offset, direction=RAS_DIRECTION)
              for name, offset in (("T1", 10), ("FLAIR", 80))}
    mask = np.zeros(values.shape, dtype=np.uint8)
    mask[4, 3, 3] = 1
    roi = write_volume(root / "roi.nii.gz", mask, direction=RAS_DIRECTION)
    zones = np.zeros_like(mask)
    zones[4, 3, [2, 3, 5, 6]] = [1, 2, 5, 6]
    return images, roi, zones


def fingerprint(path):
    return {"size_bytes": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def zone_rows(zone, *, key=KEY, variant="b32", feature=FEATURE):
    identity = dict(zip(KEY_COLUMNS, (*key, "fixed_k2", variant, zone, "T1")))
    main = {**identity, "zone_name": "central_habitat", "zone_status": "complete", "error": "",
            "mask_label_value": "2", feature: "12.5"}
    flair = {**main, "modality": "FLAIR", "zone_status": "blocked", "error": BLOCKED, feature: ""}
    peripheral = {**main, "zone_id": "0", "zone_name": "peripheral_habitat", "mask_label_value": "1", feature: "5.5"}
    changes = (
        ("subject_id", "sub-002", "813"),
        ("session_id", "ses-02", "771"),
        ("region_id", "lesion_002", "846"),
        ("method", "adaptive_k1to3", "772"),
        ("variant", "b16" if variant != "b16" else "b32", "904"),
        ("zone_id", "2", "902"),
        ("modality", "DWI", "907"),
    )
    decoys = [{**main, field: value, feature: sentinel} for field, value, sentinel in changes]
    if zone == "017":
        decoys.append({**main, "zone_id": "17", feature: "917"})
    return main, flair, peripheral, decoys


@dataclass
class Fixture:
    source: Path
    flair: Path
    table: Path
    indexed: bool
    zone: str = "1"
    key: tuple[str, str, str] = KEY
    variant: str = "b32"
    feature: str = FEATURE

    def rows(self):
        return zone_rows(self.zone, key=self.key, variant=self.variant, feature=self.feature)

    @property
    def args(self):
        return ["--results", self.source.parent] if self.indexed else ["--manifest", self.source, "--variant", "b32"]

    def write_rows(self, *, adverse, problem=None):
        main, flair, peripheral, decoys = self.rows()
        if not self.indexed:
            variant_row = next(row for row in decoys if row["variant"] == "b16")
            write_csv(self.table.parent.parent / "b16" / self.table.name, [variant_row])
            decoys.remove(variant_row)
        if problem == "mismatch":
            main = {**main, "mask_label_value": "3"}
        targets = ([main, main.copy()] if problem == "duplicate" else [] if problem == "missing" else [main])
        if adverse:
            rng = random.Random(731)
            other = [*decoys, peripheral]
            rng.shuffle(other)
            rows = [*other, flair, *targets]
            fields = list(main)
            rng.shuffle(fields)
            rows = [{field: row[field] for field in fields} for row in rows]
            if problem is None:
                assert all(rows.index(decoy) < rows.index(main) for decoy in [*decoys, peripheral, flair])
                assert all(rows.index(decoy) < rows.index(flair) for decoy in [*decoys, peripheral])
                assert tuple(rows[0]) != tuple(main)
        else:
            rows = [*targets, flair, peripheral, *decoys]
        write_csv(self.table, rows)


def november(root):
    images, mask, zones = image_files(root / "data")
    output = root / "output"
    manifest = output / "manifest/regions_manifest.csv"
    manifest_rows = []
    region = dict(zip(KEY_COLUMNS[:3], KEY))
    for modality, path in images.items():
        row = {**region, "region_type": "lesion", "modality": modality, "label": "1", "space_id": "native"}
        for role, volume in (("image", path), ("mask", mask)):
            row[role + "_path"] = str(volume)
            row.update({role + "_" + field: value for field, value in fingerprint(volume).items()})
        manifest_rows.append(row)
    write_csv(manifest, manifest_rows)
    write_json(manifest.with_name("run_metadata.json"), {"data_root": str(mask.parent)})
    sub, ses, roi = KEY
    unit = output / "subjects" / sub / "sessions" / ses / "regions" / roi / "habitats"
    write_json(unit / "reference/b32/completion.json", {"status": "complete"})
    for filename in ("mask.nii.gz", "mask_source_grid.nii.gz"):
        write_volume(unit / "fixed_k2/b32" / filename, zones, direction=RAS_DIRECTION)
    write_csv(output / "tables/habitats/b32/habitat_index.csv", [
        {**region, "method": "fixed_k2", "variant": "b32", "mask_label_value": label, "zone_id": zone,
         "zone_name": name} for label, zone, name in (
            (1, "0", "peripheral_habitat"), (2, "1", "central_habitat"),
            (6, "A", "Habitat A"), (6, "B", "Habitat B"),
         )
    ])
    return Fixture(manifest, images["FLAIR"], output / "tables/habitat_features/b32/habitat_features.csv", False)


def indexed(root, *, key=KEY, zone="1", variant="b32", feature=FEATURE):
    images, _, zones = image_files(root / "images")
    mask = write_volume(root / "maps/zones.nii.gz", zones, direction=RAS_DIRECTION)
    table = root / "tables/habitat_features.csv"
    report = root / "reports/qc.json"
    write_json(report, {"message": "Synthetic indexed QC record"})
    artifacts = [
        {"id": name.lower(), "role": "image", "modality": name, "space": "native", "frames": 1,
         "path": path.relative_to(root).as_posix(), "producer_fingerprint": fingerprint(path)}
        for name, path in images.items()
    ]
    artifacts.extend((
        {"id": "zones", "name": "Fixed k2", "role": "labels", "stage": "habitats", "method": "fixed_k2",
         "variant": variant, "space": "native", "frames": 1, "sources": ["t1", "flair"],
         "path": mask.relative_to(root).as_posix(), "labels": {"0": "Background", "1": "peripheral_habitat",
         "2": "central_habitat", "5": "Unbound", "6": "Conflicting"},
         "zone_bindings": [{"mask_label_value": label, "zone_id": zone}
                           for label, zone in ((1, "0"), (2, zone), (6, "A"), (6, "B"))]},
        {"id": "qc", "role": "recorded_qc", "source": "zones", "path": report.relative_to(root).as_posix()},
    ))
    document = {
        "format": "radiomics-results", "version": 1,
        "run": {"id": "synthetic-indexed", "producer": "synthetic-producer", "producer_version": "1.0",
                "protocol": {"id": "synthetic-brain", "version": "1"}},
        "artifacts": [{"id": "zone-features", "role": "table", "stage": "habitat-features",
                       "path": table.relative_to(root).as_posix(), "row_key": list(KEY_COLUMNS)}],
        "regions": [
            {"subject": "sub-002", "session": key[1], "roi": key[2], "artifacts": []},
            {"subject": key[0], "session": key[1], "roi": key[2], "artifacts": artifacts,
             "table_rows": [{"table": "zone-features", "source": "zones",
                            "key": [*key, "fixed_k2", variant, zone_id, modality]}
                           for zone_id, modality in ((zone, "T1"), (zone, "FLAIR"), ("0", "T1"))]},
        ],
    }
    path = root / "results.json"
    write_json(path, document)
    return Fixture(path, images["FLAIR"], table, True, zone=zone, key=key, variant=variant, feature=feature)


def rebind(fixture):
    index = json.loads(fixture.source.read_text(encoding="utf-8"))
    region = index["regions"][1]
    labels = next(item for item in region["artifacts"] if item["id"] == "zones")
    next(item for item in labels["zone_bindings"] if item["mask_label_value"] == 2)["zone_id"] = "017"
    for row in region["table_rows"]:
        if row["key"][5] == "1":
            row["key"][5] = "017"
    write_json(fixture.source, index)
    fixture.zone = "017"


def two_tables(fixture):
    index = json.loads(fixture.source.read_text(encoding="utf-8"))
    primary, = index["artifacts"]
    primary["name"] = PRIMARY_TABLE
    alternate = fixture.source.parent / "tables/alternate.csv"
    index["artifacts"].append({
        **primary, "id": "alternate-features", "name": ALTERNATE_TABLE,
        "path": alternate.relative_to(fixture.source.parent).as_posix(),
    })
    selectors = index["regions"][1]["table_rows"]
    target = next(item for item in selectors if item["key"][-2:] == [fixture.zone, "T1"])
    selectors.append({**target, "table": "alternate-features"})
    write_json(fixture.source, index)
    return alternate


def reorder_tables(fixture):
    index = json.loads(fixture.source.read_text(encoding="utf-8"))
    index["artifacts"].reverse()
    index["regions"][1]["table_rows"].reverse()
    write_json(fixture.source, index)


def alternate_rows(fixture, path, *, duplicate=False, zone_name=None):
    main, _, _, decoys = fixture.rows()
    alternate = {**main, fixture.feature: "18.75"}
    if zone_name is not None:
        alternate["zone_name"] = zone_name
    targets = [alternate, alternate.copy()] if duplicate else [alternate]
    write_csv(path, [*reversed(decoys), *targets])


def indexed_blind_text(fixture, *, reason_suffix=""):
    index = json.loads(fixture.source.read_text(encoding="utf-8"))
    label_map = next(item for item in index["regions"][1]["artifacts"] if item["id"] == "zones")
    context = "/".join(fixture.key)
    label_map["name"] = "Fixed k2 for " + context
    label_map["labels"]["2"] = "central_habitat for " + context
    write_json(fixture.source, index)
    main, flair, peripheral, decoys = fixture.rows()
    main["zone_name"] = label_map["labels"]["2"]
    flair["zone_name"] = label_map["labels"]["2"]
    flair["error"] = f"{BLOCKED} Affected region {context}." + reason_suffix.format(subject=fixture.key[0])
    write_csv(fixture.table, [*decoys, peripheral, main, flair])


def indexed_short_id(root):
    fixture = indexed(root, key=("1", *KEY[1:]), zone="017", variant="b16", feature="original_firstorder_Percentile10")
    indexed_blind_text(fixture, reason_suffix=SHORT_ID_REASON)
    alternate_rows(fixture, two_tables(fixture), zone_name="central_habitat for " + "/".join(fixture.key))
    return fixture
