# datumlock

An assistant's opinion of a render is not a caliper reading.

`datumlock` is a zero-dependency Python 3.11+ stdlib CAD metrology gate (`0` external packages, no `numpy`, no `trimesh`). It checks raw `.stl` bytes and Autodesk Fusion export manifests *before* you commit plastic to a 12-hour print plate:

1. **Raw binary & ASCII `.stl` metrology** ([`datumlock/stl_datum.py`](datumlock/stl_datum.py)) — Parses IEEE-754 binary STLs directly via `struct` (including binary STLs whose 80-byte header starts with `solid `), computes exact bounding boxes, runs directed half-edge manifold checks (`0` open seams, `0` non-manifold edges at `1e-4 mm` weld tolerance), and measures mating-zone datum drift (`cylindrical_bore`, `cylindrical_boss`, `plane`, and `locked_vertices`). Built to catch a `1.24 mm` Catmull-Clark bearing socket shrinkage or torn split-normal seam (`0.000 mm` lock regression) before slicing.
2. **Autodesk Fusion unit-scale & thread audit** ([`datumlock/fusion_audit.py`](datumlock/fusion_audit.py)) — Catches the `10x` / `0.1x` `cm`/`mm` scale trap from Fusion's internal `ValueInput` centimeter API, rejects cosmetic-only thread decals (`isModeled: false`), and validates `M8–M48` ISO metric threads (`6g`/`6H`) against FDM 3D-printable radial clearance and layer-height envelopes.
3. **Fail-closed CLI** ([`datumlock/cli.py`](datumlock/cli.py)) — Exits `0` on clean parts, `2` on geometry or clearance violations, and `1` on malformed inputs.

---

## Quick Start

```bash
# Run the live synthetic demo: locked flange vs. -1.24 mm Catmull-Clark shrinkage + Fusion traps (<20 ms)
python3 -B -m datumlock demo

# Inspect raw binary or ASCII STL bounding box and manifold topology
python3 -B -m datumlock stl-check part.stl

# Verify mating-zone datum locks against a JSON tolerance contract
python3 -B -m datumlock datum-lock part.stl --contract flange_contract.json

# Validate a single M8-M48 3D-printable thread or a full Fusion export manifest
python3 -B -m datumlock thread-check --spec M24x3.0 --role external --class 6g --clearance 0.18 --layer-height 0.20
python3 -B -m datumlock thread-check fusion_manifest.json --stl part.stl
```

---

## Core Commands

| Command | What it checks | Exit `2` when |
|---|---|---|
| `datumlock stl-check <file.stl>` | Binary/ASCII `.stl` parse, bounding box, directed half-edge manifold check (`1e-4 mm` weld). | Open edges, non-manifold edges, or degenerate facets found. |
| `datumlock datum-lock <file.stl> --contract <c.json>` | Manifold topology + bounding box + `cylindrical_bore`, `plane`, and `locked_vertices` drift. | Any mating datum drifts past `max_drift_mm` (e.g. `0.000 mm` lock violation). |
| `datumlock thread-check [manifest.json]` | Fusion `10x`/`0.1x` `cm`/`mm` unit scale, `isModeled: true`, and `M8–M48` (`6g`/`6H`) FDM clearance & layer height. | `cm` unit leak, `10x` scale ratio, cosmetic thread, or out-of-envelope clearance. |
| `datumlock demo` | Synthesizes a watertight locked flange, a `-1.24 mm` shrunken torn-seam flange, and a bad Fusion manifest in a temp dir. | Any trap fails to trigger. |

---

## Example Tolerance Contract

```json
{
  "part_name": "608-bearing-flange",
  "require_manifold": true,
  "max_open_edges": 0,
  "weld_tol_mm": 0.0001,
  "bbox_target_mm": [50.0, 50.0, 12.0],
  "bbox_tol_mm": 0.05,
  "zones": [
    {
      "name": "bearing-socket-bore",
      "kind": "cylindrical_bore",
      "axis": "z",
      "axis_min_mm": 0.0,
      "axis_max_mm": 12.0,
      "center_mm": [0.0, 0.0],
      "nominal_diameter_mm": 22.0,
      "search_radial_band_mm": 2.5,
      "max_drift_mm": 0.005,
      "min_vertex_count": 16
    },
    {
      "name": "mating-base-plane",
      "kind": "plane",
      "axis": "z",
      "nominal_position_mm": 0.0,
      "max_drift_mm": 0.001,
      "min_vertex_count": 16
    }
  ]
}
```

---

## Development

```bash
mypy --strict datumlock tests
python3 -B -m unittest discover -s tests -v
python3 -B -m datumlock demo
```

## License

This revision is source-available under [MIT + NO CLAUDE (MITNC-1.0)](LICENSE), not MIT. Earlier copies distributed under MIT remain under their original terms.
