"""datumlock: Pure Python stdlib CAD metrology and geometry gate."""

from __future__ import annotations

from datumlock.fusion_audit import (
    METRIC_THREAD_TABLE,
    FusionAuditReport,
    ThreadCheckResult,
    audit_fusion_manifest,
    check_unit_scale,
    validate_metric_thread,
)
from datumlock.stl_datum import (
    BoundingBox,
    DatumAuditReport,
    DatumContract,
    DatumZone,
    StlFormatError,
    StlMesh,
    Triangle,
    ZoneAuditResult,
    check_datum_lock,
    encode_ascii_stl,
    encode_binary_stl,
    generate_mating_flange_triangles,
    load_datum_contract,
    load_stl,
    parse_stl_bytes,
    write_binary_stl,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "BoundingBox",
    "DatumAuditReport",
    "DatumContract",
    "DatumZone",
    "FusionAuditReport",
    "METRIC_THREAD_TABLE",
    "StlFormatError",
    "StlMesh",
    "ThreadCheckResult",
    "Triangle",
    "ZoneAuditResult",
    "audit_fusion_manifest",
    "check_datum_lock",
    "check_unit_scale",
    "encode_ascii_stl",
    "encode_binary_stl",
    "generate_mating_flange_triangles",
    "load_datum_contract",
    "load_stl",
    "parse_stl_bytes",
    "validate_metric_thread",
    "write_binary_stl",
]
