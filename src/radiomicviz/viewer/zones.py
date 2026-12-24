"""Resolve a selected mask voxel to a recorded row in either viewer input format."""

from dataclasses import dataclass

from ._tables import RowLookupError, feature_parts

ZONE_KEY = ("subject_id", "session_id", "region_id", "method", "variant", "zone_id", "modality")
_RECORDED_STATUSES = {"blocked", "complete", "complete_with_failures", "failed", "skipped", "not recorded"}


@dataclass(frozen=True)
class ZoneBinding:
    label: int
    zone_id: str
    name: str

    def public(self, scrub_text=str):
        return {"label": self.label, "zone_id": scrub_text(self.zone_id), "name": scrub_text(self.name)}


@dataclass(frozen=True)
class ZoneScope:
    region: tuple[str, str, str]
    method: str
    variant: str
    bindings: tuple[ZoneBinding, ...]

    def select(self, raw_label, modality, lookup, *, visible_region, scrub_text=str):
        try:
            label = int(raw_label)
        except (TypeError, ValueError):
            raise RowLookupError("No label voxel at this location.") from None
        if label == 0:
            raise RowLookupError("Background. No zone selected.")
        candidates = [binding for binding in self.bindings if binding.label == label]
        if not candidates:
            raise RowLookupError(f"Label {label} has no recorded zone binding.")
        if len(candidates) != 1:
            raise RowLookupError(f"Label {label} has conflicting zone bindings.")
        binding = candidates[0]
        key = dict(zip(ZONE_KEY, (*self.region, self.method, self.variant, binding.zone_id, modality)))
        row = lookup(key)
        recorded_label = row.get("mask_label_value")
        if recorded_label not in (None, ""):
            try:
                matches_label = int(recorded_label) == label
            except ValueError:
                matches_label = False
            if not matches_label:
                raise RowLookupError("The recorded row disagrees with the mask label.")
        identity = (*visible_region, self.method, self.variant, scrub_text(binding.zone_id), modality)
        status = row.get("zone_status") or "not recorded"
        return {
            "identity": dict(zip(ZONE_KEY, identity)),
            "label": label,
            "name": scrub_text(row.get("zone_name") or binding.name),
            "status": status if status in _RECORDED_STATUSES else scrub_text(status),
            "reason": scrub_text(row.get("error") or row.get("reason") or ""),
            "measurements": [{"feature": name, "value": value} for name, value in row.items()
                             if feature_parts(name)],
        }
