"""Autodesk Fusion CAD export & ISO metric 3D-printable thread audit.

Catches three recurring CAD-to-printer defects before slicing:
1. Autodesk Fusion `10x` / `0.1x` `cm`/`mm` unit-scale trap (`ValueInput` cm API).
2. Cosmetic-only threads (`isModeled: false`) that vanish from exported `.stl`/`.3mf`.
3. `M8-M48` metric thread clearance offsets outside safe ISO `6g`/`6H` + FDM envelopes.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from datumlock.stl_datum import BoundingBox

# ISO 261 standard coarse pitch (mm) and common fine pitches (mm) for M8..M48.
METRIC_THREAD_TABLE: dict[int, tuple[float, tuple[float, ...]]] = {
    8: (1.25, (1.0, 0.75)),
    10: (1.50, (1.25, 1.0)),
    12: (1.75, (1.5, 1.25)),
    14: (2.00, (1.5, 1.25)),
    16: (2.00, (1.5, 1.0)),
    18: (2.50, (2.0, 1.5)),
    20: (2.50, (2.0, 1.5)),
    22: (2.50, (2.0, 1.5)),
    24: (3.00, (2.0, 1.5)),
    27: (3.00, (2.0, 1.5)),
    30: (3.50, (3.0, 2.0, 1.5)),
    33: (3.50, (3.0, 2.0)),
    36: (4.00, (3.0, 2.0)),
    39: (4.00, (3.0, 2.0)),
    42: (4.50, (4.0, 3.0, 2.0)),
    45: (4.50, (4.0, 3.0, 2.0)),
    48: (5.00, (4.0, 3.0, 2.0)),
}

_SPEC_RE = re.compile(r"^[Mm](\d+(?:\.\d+)?)(?:\s*[xX]\s*(\d+(?:\.\d+)?))?$")


@dataclass(frozen=True)
class ScaleCheckResult:
    """Result of checking declared units and measured dimensions for 10x scale errors."""

    passed: bool
    declared_units: str
    expected_units: str
    ratios: tuple[float, ...] | None
    violations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "declared_units": self.declared_units,
            "expected_units": self.expected_units,
            "ratios": None if self.ratios is None else [round(r, 4) for r in self.ratios],
            "violations": list(self.violations),
        }


@dataclass(frozen=True)
class ThreadCheckResult:
    """Validation result for a single M8-M48 metric thread feature."""

    name: str
    designation: str
    nominal_mm: float
    pitch_mm: float
    role: str
    tolerance_class: str
    is_modeled: bool
    iso_fundamental_dev_mm: float
    pitch_diameter_mm: float
    minor_diameter_mm: float
    radial_clearance_mm: float
    min_fdm_clearance_mm: float
    max_fdm_clearance_mm: float
    passed: bool
    violations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "designation": self.designation,
            "nominal_mm": self.nominal_mm,
            "pitch_mm": self.pitch_mm,
            "role": self.role,
            "tolerance_class": self.tolerance_class,
            "is_modeled": self.is_modeled,
            "iso_fundamental_dev_mm": round(self.iso_fundamental_dev_mm, 4),
            "pitch_diameter_mm": round(self.pitch_diameter_mm, 4),
            "minor_diameter_mm": round(self.minor_diameter_mm, 4),
            "radial_clearance_mm": round(self.radial_clearance_mm, 4),
            "fdm_clearance_window_mm": [
                round(self.min_fdm_clearance_mm, 4),
                round(self.max_fdm_clearance_mm, 4),
            ],
            "passed": self.passed,
            "violations": list(self.violations),
        }


@dataclass(frozen=True)
class FusionAuditReport:
    """Combined Fusion CAD export manifest audit report."""

    part_name: str
    passed: bool
    scale_check: ScaleCheckResult
    thread_results: tuple[ThreadCheckResult, ...]
    violations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "part_name": self.part_name,
            "passed": self.passed,
            "scale_check": self.scale_check.to_dict(),
            "threads": [t.to_dict() for t in self.thread_results],
            "violations": list(self.violations),
        }


def parse_metric_designation(designation: str) -> tuple[int, float]:
    """Parse an ISO metric thread designation like ``M12`` or ``M24x3.0``."""
    match = _SPEC_RE.match(designation.strip())
    if not match:
        raise ValueError(
            f"Invalid metric thread designation {designation!r}; expected format like 'M12' or 'M24x3.0'"
        )
    nom_float = float(match.group(1))
    if not nom_float.is_integer():
        raise ValueError(f"Unsupported non-integer M-series nominal diameter: {designation!r}")
    nominal = int(nom_float)
    if nominal not in METRIC_THREAD_TABLE:
        raise ValueError(
            f"Thread {designation!r} outside supported M8-M48 table "
            f"(supported sizes: {', '.join(f'M{k}' for k in sorted(METRIC_THREAD_TABLE))})"
        )
    coarse_pitch, fine_pitches = METRIC_THREAD_TABLE[nominal]
    if match.group(2) is None:
        return nominal, coarse_pitch
    pitch = float(match.group(2))
    allowed = (coarse_pitch, *fine_pitches)
    if not any(math.isclose(pitch, p, rel_tol=0.0, abs_tol=1e-4) for p in allowed):
        allowed_str = ", ".join(f"{p:g}" for p in allowed)
        raise ValueError(
            f"Unsupported pitch {pitch:g} mm for M{nominal}; expected one of [{allowed_str}]"
        )
    return nominal, pitch


def iso_fundamental_deviation_mm(pitch_mm: float, tolerance_class: str) -> float:
    """Return ISO 965-1 fundamental deviation magnitude in mm for ``6g`` or ``6H``."""
    cls = tolerance_class.strip()
    if cls == "6H":
        return 0.0
    if cls == "6g":
        # ISO 965-1 formula for position 'g': |es| = (15 + 11 * P) micrometers
        return round((15.0 + 11.0 * pitch_mm) / 1000.0, 4)
    raise ValueError(f"Unsupported tolerance class {tolerance_class!r}; expected '6g' or '6H'")


def fdm_clearance_envelope_mm(pitch_mm: float, tolerance_class: str) -> tuple[float, float]:
    """Compute safe FDM 3D-printable radial clearance offset window `(min_mm, max_mm)`.

    Metal ISO `6g/6H` clearances (`0.028-0.071 mm`) fuse on FDM nozzles, while
    excessive clearance strips >40% of thread flank engagement (`H1 = 0.5413 * P`).
    """
    es = iso_fundamental_deviation_mm(pitch_mm, tolerance_class)
    min_clear = max(0.10, round(es + 0.06, 3))
    max_clear = min(0.45, round(0.22 * pitch_mm, 3))
    return (min_clear, max_clear)


def check_unit_scale(
    *,
    declared_units: str,
    expected_units: str = "mm",
    actual_dims_mm: tuple[float, float, float] | None = None,
    expected_dims_mm: tuple[float, float, float] | None = None,
    rel_tol: float = 0.05,
) -> ScaleCheckResult:
    """Detect Autodesk Fusion `10x` / `0.1x` `cm`/`mm` scale traps and unit drift."""
    violations: list[str] = []
    decl_norm = declared_units.strip().lower()
    exp_norm = expected_units.strip().lower()

    if decl_norm != exp_norm:
        if decl_norm in ("cm", "centimeter", "centimeters") and exp_norm == "mm":
            violations.append(
                "UNIT_SCALE_CM_EXPORT: manifest declares 'cm' (Autodesk Fusion internal API unit) "
                "instead of 'mm' — risk of 10x scale error"
            )
        else:
            violations.append(
                f"UNIT_MISMATCH: manifest declares {declared_units!r}, expected {expected_units!r}"
            )

    ratios: tuple[float, ...] | None = None
    if actual_dims_mm is not None and expected_dims_mm is not None:
        ratio_list: list[float] = []
        for axis_name, actual, expected in zip(("X", "Y", "Z"), actual_dims_mm, expected_dims_mm):
            if expected <= 0.0:
                violations.append(f"INVALID_EXPECTED_DIM_{axis_name}: expected dimension must be > 0")
                continue
            ratio = actual / expected
            ratio_list.append(ratio)
            if 9.0 <= ratio <= 11.0:
                violations.append(
                    f"UNIT_SCALE_10X[{axis_name}]: actual={actual:.3f} mm is {ratio:.2f}x "
                    f"expected={expected:.3f} mm (classic Fusion cm/mm 10x export trap)"
                )
            elif 0.09 <= ratio <= 0.11:
                violations.append(
                    f"UNIT_SCALE_0_1X[{axis_name}]: actual={actual:.3f} mm is {ratio:.3f}x "
                    f"expected={expected:.3f} mm (classic Fusion mm/cm 0.1x export trap)"
                )
            elif abs(ratio - 1.0) > rel_tol:
                violations.append(
                    f"DIM_OUT_OF_SCALE[{axis_name}]: actual={actual:.3f} mm vs "
                    f"expected={expected:.3f} mm (ratio={ratio:.3f}, allowed ±{rel_tol * 100:.1f}%)"
                )
        ratios = tuple(ratio_list)

    return ScaleCheckResult(
        passed=len(violations) == 0,
        declared_units=declared_units,
        expected_units=expected_units,
        ratios=ratios,
        violations=tuple(violations),
    )


def validate_metric_thread(
    *,
    designation: str,
    role: str,
    tolerance_class: str,
    is_modeled: bool,
    radial_clearance_mm: float,
    name: str = "thread",
    layer_height_mm: float | None = None,
) -> ThreadCheckResult:
    """Validate an `M8-M48` metric thread for modeled geometry and FDM clearance."""
    violations: list[str] = []
    role_norm = role.strip().lower()
    cls = tolerance_class.strip()

    try:
        nominal, pitch = parse_metric_designation(designation)
    except ValueError as exc:
        return ThreadCheckResult(
            name=name,
            designation=designation,
            nominal_mm=0.0,
            pitch_mm=0.0,
            role=role_norm,
            tolerance_class=cls,
            is_modeled=bool(is_modeled),
            iso_fundamental_dev_mm=0.0,
            pitch_diameter_mm=0.0,
            minor_diameter_mm=0.0,
            radial_clearance_mm=radial_clearance_mm,
            min_fdm_clearance_mm=0.0,
            max_fdm_clearance_mm=0.0,
            passed=False,
            violations=(f"INVALID_THREAD_SPEC[{name}]: {exc}",),
        )

    if role_norm not in ("external", "internal"):
        violations.append(
            f"INVALID_THREAD_ROLE[{name}]: role {role!r} must be 'external' or 'internal'"
        )
    elif role_norm == "external" and cls != "6g":
        violations.append(
            f"CLASS_ROLE_MISMATCH[{name}]: external thread requires class '6g', got {cls!r}"
        )
    elif role_norm == "internal" and cls != "6H":
        violations.append(
            f"CLASS_ROLE_MISMATCH[{name}]: internal thread requires class '6H', got {cls!r}"
        )

    if is_modeled is not True:
        violations.append(
            f"UNMODELED_THREAD[{name}]: isModeled={is_modeled!r} — cosmetic thread decals "
            f"vanish from STL/3MF exports; enable 'Modeled' in Fusion"
        )

    valid_class = cls if cls in ("6g", "6H") else ("6g" if role_norm == "external" else "6H")
    es_dev = iso_fundamental_deviation_mm(pitch, valid_class)
    min_clear, max_clear = fdm_clearance_envelope_mm(pitch, valid_class)

    # ISO 68-1 basic pitch & minor diameters
    pitch_diam = float(nominal) - 0.649519 * pitch
    minor_diam = float(nominal) - 1.082532 * pitch

    if radial_clearance_mm < min_clear - 1e-9:
        violations.append(
            f"CLEARANCE_TOO_TIGHT[{name}]: radial_clearance={radial_clearance_mm:.3f} mm < "
            f"min FDM envelope {min_clear:.3f} mm for M{nominal}x{pitch:g} ({valid_class}) — thread will seize"
        )
    elif radial_clearance_mm > max_clear + 1e-9:
        violations.append(
            f"CLEARANCE_TOO_LOOSE[{name}]: radial_clearance={radial_clearance_mm:.3f} mm > "
            f"max FDM envelope {max_clear:.3f} mm for M{nominal}x{pitch:g} ({valid_class}) — flank shear risk"
        )

    if layer_height_mm is not None:
        max_layer = round(0.25 * pitch, 4)
        if layer_height_mm <= 0.0:
            violations.append(f"INVALID_LAYER_HEIGHT[{name}]: layer_height_mm must be > 0")
        elif layer_height_mm > max_layer + 1e-9:
            violations.append(
                f"LAYER_HEIGHT_TOO_COARSE[{name}]: layer_height={layer_height_mm:.3f} mm > "
                f"0.25 * pitch ({max_layer:.3f} mm) for M{nominal}x{pitch:g}"
            )

    return ThreadCheckResult(
        name=name,
        designation=f"M{nominal}x{pitch:g}",
        nominal_mm=float(nominal),
        pitch_mm=pitch,
        role=role_norm,
        tolerance_class=cls,
        is_modeled=bool(is_modeled),
        iso_fundamental_dev_mm=es_dev,
        pitch_diameter_mm=pitch_diam,
        minor_diameter_mm=minor_diam,
        radial_clearance_mm=radial_clearance_mm,
        min_fdm_clearance_mm=min_clear,
        max_fdm_clearance_mm=max_clear,
        passed=len(violations) == 0,
        violations=tuple(violations),
    )


def _dims_from_list(raw: Any, field: str) -> tuple[float, float, float] | None:
    if raw is None:
        return None
    if not isinstance(raw, list) or len(raw) != 3:
        raise ValueError(f"{field} must be a 3-element [x, y, z] list")
    return (float(raw[0]), float(raw[1]), float(raw[2]))


def audit_fusion_manifest(
    manifest: dict[str, Any],
    *,
    measured_bbox: BoundingBox | None = None,
) -> FusionAuditReport:
    """Audit a Fusion CAD export manifest JSON dict (optionally paired with a real STL bbox)."""
    part_name = str(manifest.get("part_name", "unnamed-fusion-part"))
    declared_units = str(manifest.get("units", manifest.get("export_units", "mm")))
    expected_units = str(manifest.get("expected_units", "mm"))
    rel_tol = float(manifest.get("scale_rel_tol", 0.05))
    default_layer = (
        None if manifest.get("layer_height_mm") is None else float(manifest["layer_height_mm"])
    )

    actual_dims = (
        measured_bbox.dimensions
        if measured_bbox is not None
        else _dims_from_list(manifest.get("actual_dims_mm"), "actual_dims_mm")
    )
    expected_dims = _dims_from_list(manifest.get("expected_dims_mm"), "expected_dims_mm")

    scale_result = check_unit_scale(
        declared_units=declared_units,
        expected_units=expected_units,
        actual_dims_mm=actual_dims,
        expected_dims_mm=expected_dims,
        rel_tol=rel_tol,
    )

    thread_entries: list[dict[str, Any]] = []
    if isinstance(manifest.get("threads"), list):
        thread_entries.extend(manifest["threads"])
    if isinstance(manifest.get("features"), list):
        for feat in manifest["features"]:
            if isinstance(feat, dict) and str(feat.get("type", "")).lower() == "thread":
                thread_entries.append(feat)

    thread_results: list[ThreadCheckResult] = []
    all_violations: list[str] = list(scale_result.violations)

    for idx, entry in enumerate(thread_entries):
        t_name = str(entry.get("name", f"thread-{idx + 1}"))
        designation = str(entry.get("designation", entry.get("size", "")))
        role = str(entry.get("role", "external" if entry.get("isInternal") is False else "internal" if entry.get("isInternal") is True else "external"))
        default_cls = "6g" if role.lower() == "external" else "6H"
        tol_class = str(entry.get("class", entry.get("tolerance_class", default_cls)))
        raw_modeled = entry.get("isModeled", entry.get("is_modeled", False))
        is_modeled = raw_modeled is True
        clearance = float(
            entry.get("radial_clearance_mm", entry.get("clearance_offset_mm", 0.0))
        )
        t_layer = (
            default_layer
            if entry.get("layer_height_mm") is None
            else float(entry["layer_height_mm"])
        )
        res = validate_metric_thread(
            designation=designation,
            role=role,
            tolerance_class=tol_class,
            is_modeled=is_modeled,
            radial_clearance_mm=clearance,
            name=t_name,
            layer_height_mm=t_layer,
        )
        thread_results.append(res)
        all_violations.extend(res.violations)

    return FusionAuditReport(
        part_name=part_name,
        passed=len(all_violations) == 0,
        scale_check=scale_result,
        thread_results=tuple(thread_results),
        violations=tuple(all_violations),
    )


def load_fusion_manifest(path: str | Path) -> dict[str, Any]:
    """Read a Fusion export manifest JSON file from disk."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Fusion manifest JSON root must be an object")
    return data
