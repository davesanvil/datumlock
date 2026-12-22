"""Raw binary & ASCII .stl parser, manifold checker, and mating-zone datum lock.

Zero external dependencies: uses only Python stdlib (`struct`, `math`, `json`).
Verifies exact bounding boxes, directed half-edge manifold integrity, and
mating-zone datum drift directly against raw `.stl` bytes on disk.
"""

from __future__ import annotations

import json
import math
import struct
import time
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

Vec3 = tuple[float, float, float]
VertexKey = tuple[int, int, int]

DEFAULT_MAX_BYTES = 16 * 1024 * 1024
_MAX_COORD_MM = 1e9
_MIN_SAMPLES = 8
_BINARY_HEADER_LEN = 80
_BINARY_TRIANGLE_STRUCT = struct.Struct("<12fH")
_BINARY_TRIANGLE_SIZE = _BINARY_TRIANGLE_STRUCT.size  # 50 bytes


class StlFormatError(ValueError):
    """Raised when an STL buffer or file is truncated, empty, or malformed."""


@dataclass(frozen=True)
class Triangle:
    """Single STL facet consisting of a normal vector and three 3D vertices."""

    normal: Vec3
    v0: Vec3
    v1: Vec3
    v2: Vec3


@dataclass(frozen=True)
class BoundingBox:
    """Axis-aligned bounding box in mesh units (typically millimeters)."""

    min_x: float
    min_y: float
    min_z: float
    max_x: float
    max_y: float
    max_z: float

    @property
    def size_x(self) -> float:
        return self.max_x - self.min_x

    @property
    def size_y(self) -> float:
        return self.max_y - self.min_y

    @property
    def size_z(self) -> float:
        return self.max_z - self.min_z

    @property
    def dimensions(self) -> Vec3:
        return (self.size_x, self.size_y, self.size_z)

    @property
    def center(self) -> Vec3:
        return (
            (self.min_x + self.max_x) * 0.5,
            (self.min_y + self.max_y) * 0.5,
            (self.min_z + self.max_z) * 0.5,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "min": [round(self.min_x, 6), round(self.min_y, 6), round(self.min_z, 6)],
            "max": [round(self.max_x, 6), round(self.max_y, 6), round(self.max_z, 6)],
            "size_mm": [round(self.size_x, 6), round(self.size_y, 6), round(self.size_z, 6)],
        }


@dataclass(frozen=True)
class ManifoldStats:
    """Directed half-edge manifold audit result."""

    weld_tol_mm: float
    unique_vertices: int
    directed_edges: int
    open_edges: int
    non_manifold_edges: int
    degenerate_triangles: int

    @property
    def is_watertight_manifold(self) -> bool:
        return (
            self.directed_edges > 0
            and self.open_edges == 0
            and self.non_manifold_edges == 0
            and self.degenerate_triangles == 0
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "weld_tol_mm": self.weld_tol_mm,
            "unique_vertices": self.unique_vertices,
            "directed_edges": self.directed_edges,
            "open_edges": self.open_edges,
            "non_manifold_edges": self.non_manifold_edges,
            "degenerate_triangles": self.degenerate_triangles,
            "is_watertight_manifold": self.is_watertight_manifold,
        }


@dataclass(frozen=True)
class StlMesh:
    """Parsed STL mesh with bounding box and half-edge manifold metrics."""

    format: str
    header: str
    triangles: tuple[Triangle, ...]
    bbox: BoundingBox
    manifold: ManifoldStats

    @property
    def triangle_count(self) -> int:
        return len(self.triangles)

    def unique_vertices(self, weld_tol_mm: float = 1e-4) -> list[Vec3]:
        """Return deduplicated vertices welded within `weld_tol_mm`."""
        seen: dict[VertexKey, Vec3] = {}
        for tri in self.triangles:
            for v in (tri.v0, tri.v1, tri.v2):
                key = _quantize_vertex(v, weld_tol_mm)
                if key not in seen:
                    seen[key] = v
        return list(seen.values())

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "format": self.format,
            "header": self.header,
            "triangle_count": self.triangle_count,
            "bbox": self.bbox.to_dict(),
            "manifold": self.manifold.to_dict(),
        }


@dataclass(frozen=True)
class DatumZone:
    """Single mating-zone datum requirement inside a tolerance contract.

    Supported kinds:
    - ``cylindrical_bore`` / ``cylindrical_boss``: checks measured diameter of
      vertices inside an axial band and radial capture annulus around ``center``.
    - ``plane``: checks coordinate drift along ``axis`` for vertices in a plane
      capture band.
    - ``locked_vertices``: checks that every reference ``[x, y, z]`` point is
      present in raw `.stl` vertices within ``max_drift_mm``.
    """

    name: str
    kind: str
    max_drift_mm: float = 0.001
    axis: str = "z"
    axis_min_mm: float | None = None
    axis_max_mm: float | None = None
    center_mm: tuple[float, float] = (0.0, 0.0)
    nominal_diameter_mm: float | None = None
    search_radial_band_mm: float = 3.0
    nominal_position_mm: float | None = None
    capture_band_mm: float = 0.5
    min_vertex_count: int = _MIN_SAMPLES
    locked_points: tuple[Vec3, ...] = ()


@dataclass(frozen=True)
class DatumContract:
    """JSON tolerance contract for mating-zone datum lock verification."""

    part_name: str
    require_manifold: bool = True
    max_open_edges: int = 0
    max_non_manifold_edges: int = 0
    weld_tol_mm: float = 1e-4
    bbox_target_mm: Vec3 | None = None
    bbox_tol_mm: float = 0.05
    zones: tuple[DatumZone, ...] = ()


@dataclass(frozen=True)
class ZoneAuditResult:
    """Measured datum drift for one mating zone."""

    name: str
    kind: str
    passed: bool
    matched_vertices: int
    nominal_mm: float | None
    measured_mm: float | None
    drift_mm: float | None
    max_drift_mm: float
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "passed": self.passed,
            "matched_vertices": self.matched_vertices,
            "nominal_mm": None if self.nominal_mm is None else round(self.nominal_mm, 6),
            "measured_mm": None if self.measured_mm is None else round(self.measured_mm, 6),
            "drift_mm": None if self.drift_mm is None else round(self.drift_mm, 6),
            "max_drift_mm": self.max_drift_mm,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class DatumAuditReport:
    """Full result of checking an STL mesh against a `DatumContract`."""

    part_name: str
    passed: bool
    mesh: StlMesh
    zone_results: tuple[ZoneAuditResult, ...]
    violations: tuple[str, ...]
    elapsed_ms: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "part_name": self.part_name,
            "passed": self.passed,
            "elapsed_ms": round(self.elapsed_ms, 3),
            "mesh": self.mesh.to_summary_dict(),
            "zones": [z.to_dict() for z in self.zone_results],
            "violations": list(self.violations),
        }


def _quantize_vertex(v: Vec3, weld_tol_mm: float) -> VertexKey:
    if not 0 < weld_tol_mm or not math.isfinite(weld_tol_mm) or not math.isfinite(_MAX_COORD_MM / weld_tol_mm):
        raise ValueError("weld_tol_mm must be finite, positive and usable for quantization")
    if not max(abs(v[0]), abs(v[1]), abs(v[2])) <= _MAX_COORD_MM:
        raise StlFormatError("STL vertex outside supported coordinate range")
    inv = 1.0 / weld_tol_mm
    return (
        int(round(v[0] * inv)),
        int(round(v[1] * inv)),
        int(round(v[2] * inv)),
    )


def _compute_bbox(triangles: tuple[Triangle, ...]) -> BoundingBox:
    if not triangles:
        raise StlFormatError("STL contains zero triangles")
    min_x = min_y = min_z = math.inf
    max_x = max_y = max_z = -math.inf
    for tri in triangles:
        for x, y, z in (tri.v0, tri.v1, tri.v2):
            if x < min_x:
                min_x = x
            if x > max_x:
                max_x = x
            if y < min_y:
                min_y = y
            if y > max_y:
                max_y = y
            if z < min_z:
                min_z = z
            if z > max_z:
                max_z = z
    return BoundingBox(min_x, min_y, min_z, max_x, max_y, max_z)


def compute_manifold_stats(
    triangles: tuple[Triangle, ...],
    weld_tol_mm: float = 1e-4,
) -> ManifoldStats:
    """Verify orientable 2-manifold topology via directed half-edge matching.

    Every directed half-edge ``(a, b)`` in a closed orientable surface must appear
    once and be paired with exactly one opposite half-edge ``(b, a)``.
    """
    if weld_tol_mm <= 0.0:
        raise ValueError("weld_tol_mm must be positive")

    vertices: set[VertexKey] = set()
    half_edges: dict[tuple[VertexKey, VertexKey], int] = {}
    degenerate = 0

    for tri in triangles:
        k0 = _quantize_vertex(tri.v0, weld_tol_mm)
        k1 = _quantize_vertex(tri.v1, weld_tol_mm)
        k2 = _quantize_vertex(tri.v2, weld_tol_mm)
        vertices.add(k0)
        vertices.add(k1)
        vertices.add(k2)
        if k0 == k1 or k1 == k2 or k2 == k0:
            degenerate += 1
            continue
        for a, b in ((k0, k1), (k1, k2), (k2, k0)):
            edge = (a, b)
            half_edges[edge] = half_edges.get(edge, 0) + 1

    open_edges = 0
    non_manifold_undirected: set[tuple[VertexKey, VertexKey]] = set()

    for (a, b), fwd_count in half_edges.items():
        rev_count = half_edges.get((b, a), 0)
        if fwd_count == 1 and rev_count == 1:
            continue
        if fwd_count == 1 and rev_count == 0:
            open_edges += 1
        else:
            undir = (a, b) if a < b else (b, a)
            non_manifold_undirected.add(undir)

    return ManifoldStats(
        weld_tol_mm=weld_tol_mm,
        unique_vertices=len(vertices),
        directed_edges=sum(half_edges.values()),
        open_edges=open_edges,
        non_manifold_edges=len(non_manifold_undirected),
        degenerate_triangles=degenerate,
    )


def _is_valid_binary_stl(data: bytes) -> bool:
    if len(data) < _BINARY_HEADER_LEN + 4:
        return False
    tri_count: int = struct.unpack_from("<I", data, _BINARY_HEADER_LEN)[0]
    expected_len = _BINARY_HEADER_LEN + 4 + tri_count * _BINARY_TRIANGLE_SIZE
    return tri_count > 0 and expected_len == len(data)


def _parse_binary_stl(data: bytes, weld_tol_mm: float) -> StlMesh:
    if len(data) < _BINARY_HEADER_LEN + 4:
        raise StlFormatError("Binary STL truncated before triangle count")
    header_raw = data[:_BINARY_HEADER_LEN]
    header = header_raw.split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
    tri_count: int = struct.unpack_from("<I", data, _BINARY_HEADER_LEN)[0]
    expected_len = _BINARY_HEADER_LEN + 4 + tri_count * _BINARY_TRIANGLE_SIZE
    if tri_count == 0:
        raise StlFormatError("Binary STL declares 0 triangles")
    if len(data) != expected_len:
        raise StlFormatError(
            f"Binary STL length mismatch: expected {expected_len} bytes for {tri_count} triangles, got {len(data)}"
        )

    triangles: list[Triangle] = []
    offset = _BINARY_HEADER_LEN + 4
    unpack_from = _BINARY_TRIANGLE_STRUCT.unpack_from
    for _ in range(tri_count):
        nx, ny, nz, x0, y0, z0, x1, y1, z1, x2, y2, z2, _attr = unpack_from(data, offset)
        offset += _BINARY_TRIANGLE_SIZE
        vals = (nx, ny, nz, x0, y0, z0, x1, y1, z1, x2, y2, z2)
        if not all(math.isfinite(val) for val in vals):
            raise StlFormatError("Binary STL contains non-finite float32 coordinate")
        triangles.append(
            Triangle(
                normal=(nx, ny, nz),
                v0=(x0, y0, z0),
                v1=(x1, y1, z1),
                v2=(x2, y2, z2),
            )
        )

    tri_tuple = tuple(triangles)
    return StlMesh(
        format="binary",
        header=header,
        triangles=tri_tuple,
        bbox=_compute_bbox(tri_tuple),
        manifold=compute_manifold_stats(tri_tuple, weld_tol_mm=weld_tol_mm),
    )


def _parse_ascii_stl(data: bytes, weld_tol_mm: float) -> StlMesh:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise StlFormatError("ASCII STL is not valid UTF-8") from exc

    lines = iter(line.split() for line in text.splitlines() if line.strip())

    def expect(*words: str) -> None:
        if tuple(w.lower() for w in next(lines, [])) != words:
            raise StlFormatError(f"Expected ASCII STL {' '.join(words)}")

    def vector(parts: list[str]) -> Vec3:
        if len(parts) != 3:
            raise StlFormatError("Expected three ASCII STL coordinates")
        try:
            xyz = (float(parts[0]), float(parts[1]), float(parts[2]))
        except ValueError as exc:
            raise StlFormatError("Invalid ASCII STL number") from exc
        if not all(math.isfinite(x) for x in xyz):
            raise StlFormatError("Non-finite ASCII STL number")
        return xyz

    triangles: list[Triangle] = []
    header = ""
    for opening in lines:
        if opening[0].lower() != "solid":
            raise StlFormatError("Expected ASCII STL solid")
        name = opening[1:]
        count = len(triangles)
        if not count:
            header = " ".join(name)
        for parts in lines:
            if parts[0].lower() == "endsolid":
                if parts[1:] and parts[1:] != name:
                    raise StlFormatError("Mismatched ASCII STL solid name")
                if len(triangles) == count:
                    raise StlFormatError("Empty ASCII STL solid")
                break
            if [w.lower() for w in parts[:2]] != ["facet", "normal"]:
                raise StlFormatError("Expected ASCII STL facet normal")
            normal = vector(parts[2:])
            expect("outer", "loop")
            vertices = []
            for _ in range(3):
                vertex = next(lines, [])
                if not vertex or vertex[0].lower() != "vertex":
                    raise StlFormatError("Expected ASCII STL vertex")
                vertices.append(vector(vertex[1:]))
            expect("endloop")
            expect("endfacet")
            triangles.append(Triangle(normal, vertices[0], vertices[1], vertices[2]))
        else:
            raise StlFormatError("Missing ASCII STL endsolid")

    tri_tuple = tuple(triangles)
    return StlMesh(
        format="ascii",
        header=header,
        triangles=tri_tuple,
        bbox=_compute_bbox(tri_tuple),
        manifold=compute_manifold_stats(tri_tuple, weld_tol_mm=weld_tol_mm),
    )


def parse_stl_bytes(data: bytes, weld_tol_mm: float = 1e-4) -> StlMesh:
    """Parse raw binary or ASCII STL bytes.

    Binary detection checks exact byte length (`84 + 50 * triangle_count == len(data)`)
    first so binary STLs whose 80-byte header begins with ``solid `` are never
    misclassified as ASCII.
    """
    if not data:
        raise StlFormatError("STL input is empty")
    if _is_valid_binary_stl(data):
        return _parse_binary_stl(data, weld_tol_mm=weld_tol_mm)
    stripped = data.lstrip()
    if stripped.lower().startswith(b"solid"):
        return _parse_ascii_stl(data, weld_tol_mm=weld_tol_mm)
    return _parse_binary_stl(data, weld_tol_mm=weld_tol_mm)


def load_stl(path: str | Path, weld_tol_mm: float = 1e-4, *, max_bytes: int = DEFAULT_MAX_BYTES) -> StlMesh:
    """Read at most one byte beyond the configured limit, even if the file grows."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    with Path(path).open("rb") as handle:
        raw = handle.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise StlFormatError(f"STL exceeds {max_bytes} bytes")
    return parse_stl_bytes(raw, weld_tol_mm=weld_tol_mm)


def _triangle_normal(v0: Vec3, v1: Vec3, v2: Vec3) -> Vec3:
    ux, uy, uz = v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2]
    vx, vy, vz = v2[0] - v0[0], v2[1] - v0[1], v2[2] - v0[2]
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    mag = math.sqrt(nx * nx + ny * ny + nz * nz)
    if mag == 0.0:
        return (0.0, 0.0, 0.0)
    return (nx / mag, ny / mag, nz / mag)


def encode_binary_stl(
    triangles: tuple[Triangle, ...] | list[Triangle],
    header: str = "datumlock binary stl",
) -> bytes:
    """Encode triangles into raw IEEE-754 little-endian binary STL bytes."""
    hdr = header.encode("ascii", errors="replace")[:_BINARY_HEADER_LEN]
    hdr_padded = hdr + b"\x00" * (_BINARY_HEADER_LEN - len(hdr))
    out = bytearray()
    out.extend(hdr_padded)
    out.extend(struct.pack("<I", len(triangles)))
    pack = _BINARY_TRIANGLE_STRUCT.pack
    for tri in triangles:
        out.extend(
            pack(
                tri.normal[0],
                tri.normal[1],
                tri.normal[2],
                tri.v0[0],
                tri.v0[1],
                tri.v0[2],
                tri.v1[0],
                tri.v1[1],
                tri.v1[2],
                tri.v2[0],
                tri.v2[1],
                tri.v2[2],
                0,
            )
        )
    return bytes(out)


def write_binary_stl(
    path: str | Path,
    triangles: tuple[Triangle, ...] | list[Triangle],
    header: str = "datumlock binary stl",
) -> Path:
    """Write a binary `.stl` file to disk."""
    target = Path(path)
    target.write_bytes(encode_binary_stl(triangles, header=header))
    return target


def encode_ascii_stl(
    triangles: tuple[Triangle, ...] | list[Triangle],
    name: str = "datumlock_part",
) -> bytes:
    """Encode triangles into UTF-8 ASCII STL bytes."""
    lines: list[str] = [f"solid {name}"]
    for tri in triangles:
        nx, ny, nz = tri.normal
        lines.append(f"  facet normal {nx:.6g} {ny:.6g} {nz:.6g}")
        lines.append("    outer loop")
        for vx, vy, vz in (tri.v0, tri.v1, tri.v2):
            lines.append(f"      vertex {vx:.6g} {vy:.6g} {vz:.6g}")
        lines.append("    endloop")
        lines.append("  endfacet")
    lines.append(f"endsolid {name}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def generate_mating_flange_triangles(
    *,
    outer_diameter_mm: float = 50.0,
    bore_diameter_mm: float = 22.0,
    height_mm: float = 12.0,
    segments: int = 32,
    seam_tear_triangles: int = 0,
) -> tuple[Triangle, ...]:
    """Generate a watertight cylindrical bearing flange (annular ring) mesh.

    Setting ``seam_tear_triangles > 0`` drops facets along the bore wall to
    reproduce split-normal STL seam tears for negative testing and demos.
    """
    if segments < 6:
        raise ValueError("segments must be >= 6")
    if bore_diameter_mm <= 0.0 or outer_diameter_mm <= bore_diameter_mm:
        raise ValueError("outer_diameter_mm must exceed bore_diameter_mm > 0")
    if height_mm <= 0.0:
        raise ValueError("height_mm must be > 0")

    r_out = outer_diameter_mm * 0.5
    r_in = bore_diameter_mm * 0.5

    bo: list[Vec3] = []
    to: list[Vec3] = []
    bi: list[Vec3] = []
    ti: list[Vec3] = []

    for i in range(segments):
        angle = (2.0 * math.pi * i) / segments
        c = math.cos(angle)
        s = math.sin(angle)
        bo.append((r_out * c, r_out * s, 0.0))
        to.append((r_out * c, r_out * s, height_mm))
        bi.append((r_in * c, r_in * s, 0.0))
        ti.append((r_in * c, r_in * s, height_mm))

    def _tri(a: Vec3, b: Vec3, c: Vec3) -> Triangle:
        return Triangle(normal=_triangle_normal(a, b, c), v0=a, v1=b, v2=c)

    tris: list[Triangle] = []
    dropped = 0
    for i in range(segments):
        j = (i + 1) % segments
        # Bottom annular face (-Z)
        tris.append(_tri(bo[i], bi[i], bi[j]))
        tris.append(_tri(bo[i], bi[j], bo[j]))
        # Top annular face (+Z)
        tris.append(_tri(to[i], to[j], ti[j]))
        tris.append(_tri(to[i], ti[j], ti[i]))
        # Outer wall (+R)
        tris.append(_tri(bo[i], bo[j], to[j]))
        tris.append(_tri(bo[i], to[j], to[i]))
        # Inner bearing bore wall (-R)
        if dropped < seam_tear_triangles:
            dropped += 1
        else:
            tris.append(_tri(bi[j], bi[i], ti[i]))
        if dropped < seam_tear_triangles:
            dropped += 1
        else:
            tris.append(_tri(bi[j], ti[i], ti[j]))

    return tuple(tris)


def _axis_components(v: Vec3, axis: str) -> tuple[float, float, float]:
    """Return `(axial_coord, planar_u, planar_v)` for axis `x`, `y`, or `z`."""
    ax = axis.lower()
    if ax == "z":
        return (v[2], v[0], v[1])
    if ax == "y":
        return (v[1], v[0], v[2])
    if ax == "x":
        return (v[0], v[1], v[2])
    raise ValueError(f"Unsupported axis {axis!r}; expected 'x', 'y', or 'z'")


def _audit_zone(zone: DatumZone, vertices: list[Vec3]) -> ZoneAuditResult:
    required = max(_MIN_SAMPLES, zone.min_vertex_count)
    if zone.kind in ("cylindrical_bore", "cylindrical_boss"):
        if zone.nominal_diameter_mm is None or zone.nominal_diameter_mm <= 0.0:
            raise ValueError(f"Zone {zone.name!r} requires positive nominal_diameter_mm")
        nominal_r = zone.nominal_diameter_mm * 0.5
        cx, cy = zone.center_mm
        band = zone.search_radial_band_mm
        if band <= 0:
            raise ValueError("search_radial_band_mm must be positive")
        radii: list[float] = []
        excluded = 0
        for v in vertices:
            axial, u, w = _axis_components(v, zone.axis)
            if zone.axis_min_mm is not None and axial < zone.axis_min_mm - 1e-6:
                continue
            if zone.axis_max_mm is not None and axial > zone.axis_max_mm + 1e-6:
                continue
            r = math.hypot(u - cx, w - cy)
            distance = abs(r - nominal_r)
            if distance <= band:
                radii.append(r)
            elif distance <= 2 * band or (zone.kind == "cylindrical_bore" and r < nominal_r):
                excluded += 1

        if excluded or len(radii) < required:
            return ZoneAuditResult(
                name=zone.name,
                kind=zone.kind,
                passed=False,
                matched_vertices=len(radii),
                nominal_mm=zone.nominal_diameter_mm,
                measured_mm=None,
                drift_mm=None,
                max_drift_mm=zone.max_drift_mm,
                detail=(
                    f"Excluded vertices: {excluded}. Matched {len(radii)} vertices ({required} required) "
                    f"within ±{zone.search_radial_band_mm:.3f} mm of nominal radius {nominal_r:.3f} mm"
                ),
            )

        mean_diameter = 2.0 * (sum(radii) / len(radii))
        raw_drift = mean_diameter - zone.nominal_diameter_mm
        signed_drift = 0.0 if abs(raw_drift) < 1e-6 else raw_drift
        worst_vertex_drift = max(abs(2.0 * r - zone.nominal_diameter_mm) for r in radii)
        passed = worst_vertex_drift <= zone.max_drift_mm + 1e-9
        return ZoneAuditResult(
            name=zone.name,
            kind=zone.kind,
            passed=passed,
            matched_vertices=len(radii),
            nominal_mm=zone.nominal_diameter_mm,
            measured_mm=mean_diameter,
            drift_mm=signed_drift,
            max_drift_mm=zone.max_drift_mm,
            detail=(
                f"measured={mean_diameter:.3f} mm vs nominal={zone.nominal_diameter_mm:.3f} mm "
                f"(drift={signed_drift:+.3f} mm, max_vertex_drift={worst_vertex_drift:.3f} mm, "
                f"limit=±{zone.max_drift_mm:.3f} mm)"
            ),
        )

    if zone.kind == "plane":
        if zone.nominal_position_mm is None:
            raise ValueError(f"Zone {zone.name!r} requires nominal_position_mm")
        if zone.capture_band_mm <= 0:
            raise ValueError("capture_band_mm must be positive")
        coords: list[float] = []
        excluded = 0
        for v in vertices:
            axial, _u, _w = _axis_components(v, zone.axis)
            distance = abs(axial - zone.nominal_position_mm)
            if distance <= zone.capture_band_mm:
                coords.append(axial)
            elif distance <= 2 * zone.capture_band_mm:
                excluded += 1
        if excluded or len(coords) < required:
            return ZoneAuditResult(
                name=zone.name,
                kind=zone.kind,
                passed=False,
                matched_vertices=len(coords),
                nominal_mm=zone.nominal_position_mm,
                measured_mm=None,
                drift_mm=None,
                max_drift_mm=zone.max_drift_mm,
                detail=f"Excluded vertices: {excluded}. Matched {len(coords)} vertices ({required} required) "
                       f"on plane {zone.axis}={zone.nominal_position_mm:.3f} mm",
            )
        mean_pos = sum(coords) / len(coords)
        worst_drift = max(abs(c - zone.nominal_position_mm) for c in coords)
        raw_plane_drift = mean_pos - zone.nominal_position_mm
        signed_drift = 0.0 if abs(raw_plane_drift) < 1e-6 else raw_plane_drift
        passed = worst_drift <= zone.max_drift_mm + 1e-9
        return ZoneAuditResult(
            name=zone.name,
            kind=zone.kind,
            passed=passed,
            matched_vertices=len(coords),
            nominal_mm=zone.nominal_position_mm,
            measured_mm=mean_pos,
            drift_mm=signed_drift,
            max_drift_mm=zone.max_drift_mm,
            detail=(
                f"{zone.axis}-plane measured={mean_pos:.3f} mm vs nominal={zone.nominal_position_mm:.3f} mm "
                f"(worst_drift={worst_drift:.3f} mm, limit=±{zone.max_drift_mm:.3f} mm)"
            ),
        )

    if zone.kind == "locked_vertices":
        if not zone.locked_points:
            raise ValueError(f"Zone {zone.name!r} requires non-empty locked_points")
        worst_dist = 0.0
        for target in zone.locked_points:
            tx, ty, tz = target
            best = min(
                math.sqrt((vx - tx) ** 2 + (vy - ty) ** 2 + (vz - tz) ** 2)
                for vx, vy, vz in vertices
            )
            if best > worst_dist:
                worst_dist = best
        passed = worst_dist <= zone.max_drift_mm + 1e-9
        return ZoneAuditResult(
            name=zone.name,
            kind=zone.kind,
            passed=passed,
            matched_vertices=len(zone.locked_points),
            nominal_mm=0.0,
            measured_mm=worst_dist,
            drift_mm=worst_dist,
            max_drift_mm=zone.max_drift_mm,
            detail=(
                f"checked {len(zone.locked_points)} locked datum vertices "
                f"(max_drift={worst_dist:.4f} mm, limit={zone.max_drift_mm:.4f} mm)"
            ),
        )

    raise ValueError(f"Unsupported datum zone kind: {zone.kind!r}")


def load_datum_contract(path: str | Path) -> DatumContract:
    """Load a `DatumContract` from a JSON file."""
    raw: dict[str, Any] = json.loads(Path(path).read_text(encoding="utf-8"))
    return parse_datum_contract(raw)


def _dimension(value: Any) -> float:
    if type(value) not in (float, int) or not -_MAX_COORD_MM <= value <= _MAX_COORD_MM:
        raise ValueError("Expected a finite dimension within the supported range")
    return float(value)


def parse_datum_contract(raw: dict[str, Any]) -> DatumContract:
    """Parse a JSON dict into a validated `DatumContract`."""
    if not isinstance(raw, dict) or raw.keys() - {f.name for f in fields(DatumContract)}:
        raise ValueError("Expected a datum contract with known keys only")
    if not isinstance(raw.get("zones", []), list):
        raise ValueError("zones must be a list")
    if not raw.get("zones") and raw.get("bbox_target_mm") is None:
        raise ValueError("Contract requires at least one zone or bbox_target_mm")
    part_name = str(raw.get("part_name", "unnamed-part"))
    bbox_raw = raw.get("bbox_target_mm")
    bbox_target: Vec3 | None = None
    if bbox_raw is not None:
        if not isinstance(bbox_raw, list) or len(bbox_raw) != 3:
            raise ValueError("bbox_target_mm must be a 3-element [x, y, z] list")
        bbox_target = (_dimension(bbox_raw[0]), _dimension(bbox_raw[1]), _dimension(bbox_raw[2]))

    zones: list[DatumZone] = []
    for item in raw.get("zones", []):
        if not isinstance(item, dict) or item.keys() - {f.name for f in fields(DatumZone)}:
            raise ValueError("Expected a datum zone with known keys only")
        center_raw = item.get("center_mm", [0.0, 0.0])
        locked_raw = item.get("locked_points", [])
        if not isinstance(center_raw, list) or len(center_raw) != 2:
            raise ValueError("Expected a two-coordinate center")
        if not isinstance(locked_raw, list) or any(not isinstance(pt, list) or len(pt) != 3 for pt in locked_raw):
            raise ValueError("Expected a list of three-coordinate locked points")
        locked_pts = tuple(
            (_dimension(pt[0]), _dimension(pt[1]), _dimension(pt[2])) for pt in locked_raw
        )
        zones.append(
            DatumZone(
                name=str(item["name"]),
                kind=str(item["kind"]),
                max_drift_mm=_dimension(item.get("max_drift_mm", 0.001)),
                axis=str(item.get("axis", "z")),
                axis_min_mm=(
                    None if item.get("axis_min_mm") is None else _dimension(item["axis_min_mm"])
                ),
                axis_max_mm=(
                    None if item.get("axis_max_mm") is None else _dimension(item["axis_max_mm"])
                ),
                center_mm=(_dimension(center_raw[0]), _dimension(center_raw[1])),
                nominal_diameter_mm=(
                    None
                    if item.get("nominal_diameter_mm") is None
                    else _dimension(item["nominal_diameter_mm"])
                ),
                search_radial_band_mm=_dimension(item.get("search_radial_band_mm", 3.0)),
                nominal_position_mm=(
                    None
                    if item.get("nominal_position_mm") is None
                    else _dimension(item["nominal_position_mm"])
                ),
                capture_band_mm=_dimension(item.get("capture_band_mm", 0.5)),
                min_vertex_count=int(item.get("min_vertex_count", _MIN_SAMPLES)),
                locked_points=locked_pts,
            )
        )

    return DatumContract(
        part_name=part_name,
        require_manifold=bool(raw.get("require_manifold", True)),
        max_open_edges=int(raw.get("max_open_edges", 0)),
        max_non_manifold_edges=int(raw.get("max_non_manifold_edges", 0)),
        weld_tol_mm=_dimension(raw.get("weld_tol_mm", 1e-4)),
        bbox_target_mm=bbox_target,
        bbox_tol_mm=_dimension(raw.get("bbox_tol_mm", 0.05)),
        zones=tuple(zones),
    )


def check_datum_lock(mesh: StlMesh, contract: DatumContract) -> DatumAuditReport:
    """Evaluate a parsed STL mesh against a `DatumContract`."""
    t0 = time.perf_counter()
    if not contract.zones and contract.bbox_target_mm is None:
        raise ValueError("Contract requires a zone or bounding box")
    violations: list[str] = []

    manifold = (
        mesh.manifold
        if math.isclose(mesh.manifold.weld_tol_mm, contract.weld_tol_mm, rel_tol=0.0, abs_tol=1e-12)
        else compute_manifold_stats(mesh.triangles, weld_tol_mm=contract.weld_tol_mm)
    )

    if contract.require_manifold:
        if manifold.open_edges > contract.max_open_edges:
            violations.append(
                f"OPEN_EDGES: mesh has {manifold.open_edges} open boundary edges "
                f"(allowed <= {contract.max_open_edges})"
            )
        if manifold.non_manifold_edges > contract.max_non_manifold_edges:
            violations.append(
                f"NON_MANIFOLD_EDGES: mesh has {manifold.non_manifold_edges} non-manifold edges "
                f"(allowed <= {contract.max_non_manifold_edges})"
            )
        if manifold.degenerate_triangles > 0:
            violations.append(
                f"DEGENERATE_TRIANGLES: mesh has {manifold.degenerate_triangles} degenerate facets"
            )

    if contract.bbox_target_mm is not None:
        actual = mesh.bbox.dimensions
        for axis_name, meas, target in zip(("X", "Y", "Z"), actual, contract.bbox_target_mm):
            delta = meas - target
            if abs(delta) > contract.bbox_tol_mm + 1e-9:
                violations.append(
                    f"BBOX_DRIFT_{axis_name}: measured={meas:.3f} mm vs target={target:.3f} mm "
                    f"(drift={delta:+.3f} mm, limit=±{contract.bbox_tol_mm:.3f} mm)"
                )

    vertices = mesh.unique_vertices(weld_tol_mm=contract.weld_tol_mm)
    zone_results: list[ZoneAuditResult] = []
    for zone in contract.zones:
        result = _audit_zone(zone, vertices)
        zone_results.append(result)
        if not result.passed:
            violations.append(f"ZONE_DRIFT[{zone.name}]: {result.detail}")

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return DatumAuditReport(
        part_name=contract.part_name,
        passed=len(violations) == 0,
        mesh=mesh,
        zone_results=tuple(zone_results),
        violations=tuple(violations),
        elapsed_ms=elapsed_ms,
    )
