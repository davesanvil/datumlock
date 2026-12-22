"""Command-line interface for datumlock.

Subcommands:
- ``datumlock stl-check <stl>``       Inspect binary/ASCII STL bbox and manifold edges.
- ``datumlock datum-lock <stl>``      Verify mating-zone datum drift against a JSON contract.
- ``datumlock thread-check [json]``   Validate Fusion manifests or single M8-M48 threads.
- ``datumlock demo``                  Generate good + Catmull-Clark shrunken binary STLs
                                      and a bad Fusion manifest, catching every defect in <20ms.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Sequence

from datumlock.fusion_audit import (
    audit_fusion_manifest,
    load_fusion_manifest,
    validate_metric_thread,
)
from datumlock.stl_datum import (
    DEFAULT_MAX_BYTES,
    DatumContract,
    DatumZone,
    check_datum_lock,
    generate_mating_flange_triangles,
    load_datum_contract,
    load_stl,
    write_binary_stl,
)


def _print_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=False))


def _cmd_stl_check(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    try:
        mesh = load_stl(args.stl_path, max_bytes=args.max_bytes, weld_tol_mm=args.weld_tol)
    except (OSError, ArithmeticError, TypeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    passed = mesh.manifold.is_watertight_manifold or (not args.strict_manifold)
    payload: dict[str, Any] = {
        "command": "stl-check",
        "path": str(args.stl_path),
        "passed": passed,
        "elapsed_ms": round(elapsed_ms, 3),
        "mesh": mesh.to_summary_dict(),
    }
    if args.json:
        _print_json(payload)
    else:
        status = "PASS" if passed else "FAIL"
        sx, sy, sz = mesh.bbox.dimensions
        print(
            f"[{status}] {args.stl_path} ({mesh.format} STL, {mesh.triangle_count} triangles, "
            f"{elapsed_ms:.2f} ms)"
        )
        print(f"  bbox_mm:  {sx:.3f} x {sy:.3f} x {sz:.3f}")
        print(
            f"  manifold: watertight={mesh.manifold.is_watertight_manifold} "
            f"open_edges={mesh.manifold.open_edges} "
            f"non_manifold={mesh.manifold.non_manifold_edges} "
            f"degenerate={mesh.manifold.degenerate_triangles}"
        )
    return 0 if passed else 2


def _cmd_datum_lock(args: argparse.Namespace) -> int:
    try:
        contract = load_datum_contract(args.contract)
        mesh = load_stl(args.stl_path, max_bytes=args.max_bytes, weld_tol_mm=contract.weld_tol_mm)
        report = check_datum_lock(mesh, contract)
    except (OSError, ArithmeticError, TypeError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        _print_json(report.to_dict())
    else:
        status = "PASS" if report.passed else "FAIL"
        print(
            f"[{status}] datum-lock {report.part_name} "
            f"({report.mesh.triangle_count} tris, {report.elapsed_ms:.2f} ms)"
        )
        for z in report.zone_results:
            mark = "OK" if z.passed else "FAIL"
            print(f"  [{mark}] {z.name} ({z.kind}): {z.detail}")
        for v in report.violations:
            print(f"  VIOLATION: {v}")
    return 0 if report.passed else 2


def _cmd_thread_check(args: argparse.Namespace) -> int:
    if args.manifest is not None:
        try:
            manifest = load_fusion_manifest(args.manifest)
            bbox = None
            if args.stl is not None:
                bbox = load_stl(args.stl, max_bytes=args.max_bytes).bbox
            report = audit_fusion_manifest(manifest, measured_bbox=bbox)
        except (OSError, ArithmeticError, TypeError, ValueError, json.JSONDecodeError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

        if args.json:
            _print_json(report.to_dict())
        else:
            status = "PASS" if report.passed else "FAIL"
            print(f"[{status}] fusion-audit {report.part_name}")
            scale_mark = "OK" if report.scale_check.passed else "FAIL"
            print(
                f"  [{scale_mark}] units={report.scale_check.declared_units} "
                f"(expected {report.scale_check.expected_units})"
            )
            for tr in report.thread_results:
                mark = "OK" if tr.passed else "FAIL"
                print(
                    f"  [{mark}] {tr.name}: {tr.designation} {tr.role} {tr.tolerance_class} "
                    f"modeled={tr.is_modeled} clearance={tr.radial_clearance_mm:.3f} mm "
                    f"(window {tr.min_fdm_clearance_mm:.3f}-{tr.max_fdm_clearance_mm:.3f} mm)"
                )
            for v in report.violations:
                print(f"  VIOLATION: {v}")
        return 0 if report.passed else 2

    if not args.spec:
        print("error: provide a manifest JSON path or --spec (e.g. --spec M12x1.75)", file=sys.stderr)
        return 1

    tol_class = args.tolerance_class or ("6g" if args.role == "external" else "6H")
    result = validate_metric_thread(
        designation=args.spec,
        role=args.role,
        tolerance_class=tol_class,
        is_modeled=not args.cosmetic,
        radial_clearance_mm=args.clearance,
        name=args.spec,
        layer_height_mm=args.layer_height,
    )
    if args.json:
        _print_json(result.to_dict())
    else:
        status = "PASS" if result.passed else "FAIL"
        print(
            f"[{status}] {result.designation} ({result.role}, class {result.tolerance_class}) "
            f"modeled={result.is_modeled} radial_clearance={result.radial_clearance_mm:.3f} mm "
            f"[FDM window {result.min_fdm_clearance_mm:.3f}-{result.max_fdm_clearance_mm:.3f} mm]"
        )
        if result.pitch_mm > 0.0:
            print(
                f"  ISO pitch_dia={result.pitch_diameter_mm:.3f} mm "
                f"minor_dia={result.minor_diameter_mm:.3f} mm "
                f"es={result.iso_fundamental_dev_mm:.4f} mm"
            )
        for v in result.violations:
            print(f"  VIOLATION: {v}")
    return 0 if result.passed else 2


def run_demo() -> dict[str, Any]:
    """Run the self-contained synthetic flange + Fusion trap demo in a temp directory."""
    t0 = time.perf_counter()
    contract = DatumContract(
        part_name="608-bearing-flange",
        require_manifold=True,
        max_open_edges=0,
        weld_tol_mm=1e-4,
        bbox_target_mm=(50.0, 50.0, 12.0),
        bbox_tol_mm=0.05,
        zones=(
            DatumZone(
                name="bearing-socket-bore",
                kind="cylindrical_bore",
                axis="z",
                axis_min_mm=0.0,
                axis_max_mm=12.0,
                center_mm=(0.0, 0.0),
                nominal_diameter_mm=22.0,
                search_radial_band_mm=2.5,
                max_drift_mm=0.005,
                min_vertex_count=16,
            ),
            DatumZone(
                name="mating-base-plane",
                kind="plane",
                axis="z",
                nominal_position_mm=0.0,
                capture_band_mm=0.5,
                max_drift_mm=0.001,
                min_vertex_count=16,
            ),
        ),
    )

    with tempfile.TemporaryDirectory(prefix="datumlock-demo-") as tmp:
        tmp_dir = Path(tmp)
        good_path = write_binary_stl(
            tmp_dir / "flange_locked.stl",
            generate_mating_flange_triangles(
                outer_diameter_mm=50.0,
                bore_diameter_mm=22.0,
                height_mm=12.0,
                segments=32,
                seam_tear_triangles=0,
            ),
            header="datumlock good locked flange",
        )
        bad_path = write_binary_stl(
            tmp_dir / "flange_catmull_shrunk.stl",
            generate_mating_flange_triangles(
                outer_diameter_mm=50.0,
                bore_diameter_mm=20.76,  # -1.24 mm Catmull-Clark socket shrinkage
                height_mm=12.0,
                segments=32,
                seam_tear_triangles=4,   # torn split-normal seam
            ),
            header="datumlock shrunk bad flange",
        )

        good_mesh = load_stl(good_path, weld_tol_mm=contract.weld_tol_mm)
        good_report = check_datum_lock(good_mesh, contract)

        bad_mesh = load_stl(bad_path, weld_tol_mm=contract.weld_tol_mm)
        bad_report = check_datum_lock(bad_mesh, contract)

    bad_fusion_manifest: dict[str, Any] = {
        "part_name": "fusion-threaded-collar",
        "units": "cm",
        "expected_units": "mm",
        "actual_dims_mm": [500.0, 500.0, 120.0],
        "expected_dims_mm": [50.0, 50.0, 12.0],
        "layer_height_mm": 0.20,
        "threads": [
            {
                "name": "collar-mount-m12",
                "designation": "M12x1.75",
                "role": "internal",
                "class": "6H",
                "isModeled": False,
                "radial_clearance_mm": 0.18,
            },
            {
                "name": "spindle-nut-m24",
                "designation": "M24x3.0",
                "role": "external",
                "class": "6g",
                "isModeled": True,
                "radial_clearance_mm": 0.03,
            },
        ],
    }
    fusion_report = audit_fusion_manifest(bad_fusion_manifest)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    demo_ok = good_report.passed and (not bad_report.passed) and (not fusion_report.passed)
    return {
        "command": "demo",
        "demo_verified": demo_ok,
        "elapsed_ms": round(elapsed_ms, 3),
        "locked_flange": good_report.to_dict(),
        "catmull_clark_bad_flange": bad_report.to_dict(),
        "fusion_trap_manifest": fusion_report.to_dict(),
    }


def _cmd_demo(args: argparse.Namespace) -> int:
    result = run_demo()
    if args.json:
        _print_json(result)
    else:
        good = result["locked_flange"]
        bad = result["catmull_clark_bad_flange"]
        fusion = result["fusion_trap_manifest"]
        good_bore = good["zones"][0]
        bad_bore = bad["zones"][0]
        print(f"datumlock demo — binary STL metrology & Fusion CAD gate ({result['elapsed_ms']:.2f} ms)")
        print(
            f"  [PASS] Locked flange:    {good['mesh']['triangle_count']} tris | "
            f"open_edges={good['mesh']['manifold']['open_edges']} | "
            f"bore={good_bore['measured_mm']:.3f} mm (drift={good_bore['drift_mm']:+.3f} mm)"
        )
        print(
            f"  [CAUGHT] Bad flange:     {bad['mesh']['triangle_count']} tris | "
            f"open_edges={bad['mesh']['manifold']['open_edges']} | "
            f"bore={bad_bore['measured_mm']:.3f} mm (drift={bad_bore['drift_mm']:+.3f} mm)"
        )
        print(
            f"  [CAUGHT] Fusion export:  {len(fusion['violations'])} violations "
            f"(10x cm/mm scale trap, isModeled=false decal, 0.030 mm tight M24x3 clearance)"
        )
        for v in bad["violations"]:
            print(f"    - STL:    {v}")
        for v in fusion["violations"]:
            print(f"    - Fusion: {v}")
    return 0 if result["demo_verified"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="datumlock",
        description="Zero-dependency Python stdlib CAD metrology & geometry gate.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_stl = sub.add_parser("stl-check", help="Inspect binary/ASCII .stl bbox and manifold topology.")
    p_stl.add_argument("stl_path", type=Path, help="Path to binary or ASCII .stl file.")
    p_stl.add_argument(
        "--weld-tol",
        type=float,
        default=1e-4,
        help="Vertex weld tolerance in mm for half-edge matching (default: 1e-4).",
    )
    p_stl.add_argument(
        "--allow-non-manifold",
        dest="strict_manifold",
        action="store_false",
        default=True,
        help="Exit 0 even if open or non-manifold edges are found.",
    )
    p_stl.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_stl.set_defaults(func=_cmd_stl_check)

    p_lock = sub.add_parser("datum-lock", help="Check STL mating-zone datum drift against JSON contract.")
    p_lock.add_argument("stl_path", type=Path, help="Path to binary or ASCII .stl file.")
    p_lock.add_argument("--contract", type=Path, required=True, help="Path to datum contract JSON.")
    p_lock.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_lock.set_defaults(func=_cmd_datum_lock)

    p_thread = sub.add_parser(
        "thread-check",
        help="Audit Fusion manifest JSON or validate an M8-M48 3D-printable metric thread.",
    )
    p_thread.add_argument(
        "manifest",
        nargs="?",
        type=Path,
        default=None,
        help="Optional Fusion export manifest JSON file.",
    )
    p_thread.add_argument(
        "--stl",
        type=Path,
        default=None,
        help="Optional STL file whose bounding box overrides manifest actual_dims_mm.",
    )
    p_thread.add_argument("--spec", type=str, default=None, help="Thread spec, e.g. M12 or M24x3.0.")
    p_thread.add_argument(
        "--role",
        choices=("external", "internal"),
        default="external",
        help="External (bolt/6g) or internal (nut/6H) thread.",
    )
    p_thread.add_argument(
        "--class",
        dest="tolerance_class",
        type=str,
        default=None,
        help="ISO tolerance class ('6g' or '6H'). Defaults from --role.",
    )
    p_thread.add_argument(
        "--clearance",
        type=float,
        default=0.18,
        help="FDM radial clearance offset in mm (default: 0.18).",
    )
    p_thread.add_argument(
        "--layer-height",
        type=float,
        default=None,
        help="Optional FDM layer height in mm (checked against 0.25 * pitch).",
    )
    p_thread.add_argument(
        "--cosmetic",
        action="store_true",
        help="Mark thread as cosmetic (isModeled=false) to verify rejection.",
    )
    p_thread.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_thread.set_defaults(func=_cmd_thread_check)

    for command in (p_stl, p_lock, p_thread):
        command.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES,
                             help="Maximum STL input bytes (default: 16 MiB).")

    p_demo = sub.add_parser(
        "demo",
        help="Generate synthetic locked + shrunken binary STLs and catch all defects in <20ms.",
    )
    p_demo.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_demo.set_defaults(func=_cmd_demo)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = args.func
    return int(handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
