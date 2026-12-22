<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/banner-dark.svg">
  <img src="docs/banner-light.svg" width="100%" alt="datumlock. An opinion of a render is not a caliper reading.">
</picture>

[![CI](https://github.com/davesanvil/datumlock/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/davesanvil/datumlock/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-DC9E01)](pyproject.toml)
[![License: MITNC-1.0](https://img.shields.io/badge/license-MITNC--1.0-DC9E01)](LICENSE)

An AI assistant can shrink a bearing socket by a millimeter and still show you a perfect render. `datumlock`
measures the `.stl` file itself and fails the part before it costs you a 12-hour print.

It is Python's standard library and nothing else.

## See it work

`datumlock demo` builds a good flange, a bad one and a bad Fusion export, then checks all three:

```
[PASS]   Locked flange:   256 tris | open_edges=0 | bore=22.000 mm (drift=+0.000 mm)
[CAUGHT] Bad flange:      252 tris | open_edges=6 | bore=20.760 mm (drift=-1.240 mm)
[CAUGHT] Fusion export:   6 violations (10x cm/mm scale trap, isModeled=false decal, 0.030 mm tight M24x3 clearance)
```

## Quick start

```sh
pip install git+https://github.com/davesanvil/datumlock

datumlock demo
datumlock stl-check part.stl
datumlock datum-lock part.stl --contract contract.json
datumlock thread-check --spec M24x3.0 --role external --class 6g --clearance 0.18 --layer-height 0.20
```

Exit status: 0 the part passes, 2 it doesn't, 1 the input can't be read.

## What it checks

| Command | Checks | Fails on |
|---|---|---|
| `stl-check` | Binary or ASCII `.stl`: size and mesh | Open or non-manifold edges, degenerate facets |
| `datum-lock` | The bores, planes, bosses and vertices your contract names | A vertex near a named surface that is off by more than `max_drift_mm`, or too few vertices there |
| `thread-check` | A Fusion export manifest, or one M8 to M48 metric thread | A 10x cm/mm scale error (when the manifest declares `cm`, or gives the expected size along with a measured size or `--stl`); a thread that is only a picture; a clearance that won't print |

## Say what has to fit

A contract lists the surfaces that mate with something else. This one holds a 608 bearing:

```json
{
  "part_name": "608-bearing-flange",
  "require_manifold": true,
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
      "max_drift_mm": 0.005,
      "min_vertex_count": 16
    }
  ]
}
```

Set `min_vertex_count` close to what your export really produces. A vertex that moved far from its surface is no
longer counted there, so only that number catches it.

## Input and sampling limits

STL file commands limit reads to 16 MiB by default; set `--max-bytes N` to
change that limit. Parsed meshes can use many times their input size in RAM.
Coordinates and contract dimensions must be finite and within ±1 billion mm.
ASCII files are checked as one mesh across all complete solids.

Contracts require a bounding-box target or at least one zone. Unknown contract
and zone keys are errors. Planes and cylinders need at least eight distinct
welded vertices even if `min_vertex_count` is smaller. Vertices outside the
capture band but within twice its width fail the zone. A bore also rejects
vertices farther inside the hole within its axial range. Choose bands that
keep unrelated features outside this exclusion region. These are vertex
checks, not proof of continuous surface coverage.

## Limits

- It measures the mesh, not the print. Shrinkage, elephant foot and printer calibration are still yours.
- Export one solid per `.stl`.
- Thread limits are for plastic printed on an FDM printer.

[Report a security problem](SECURITY.md)

## License

This revision is source-available under [MIT + NO CLAUDE (MITNC-1.0)](LICENSE), not MIT. Earlier copies distributed under MIT remain under their original terms.
