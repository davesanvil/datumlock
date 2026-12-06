"""Comprehensive unit and CLI tests for datumlock."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from datumlock.cli import main, run_demo
from datumlock.fusion_audit import (
    METRIC_THREAD_TABLE,
    audit_fusion_manifest,
    check_unit_scale,
    parse_metric_designation,
    validate_metric_thread,
)
from datumlock.stl_datum import (
    DatumContract,
    DatumZone,
    StlFormatError,
    Triangle,
    check_datum_lock,
    encode_ascii_stl,
    encode_binary_stl,
    generate_mating_flange_triangles,
    parse_stl_bytes,
    write_binary_stl,
)


class StlParserAndManifoldTests(unittest.TestCase):
    def test_binary_stl_roundtrip_and_bbox(self) -> None:
        tris = generate_mating_flange_triangles(
            outer_diameter_mm=50.0,
            bore_diameter_mm=22.0,
            height_mm=12.0,
            segments=32,
        )
        raw = encode_binary_stl(tris, header="flange-608")
        mesh = parse_stl_bytes(raw)
        self.assertEqual(mesh.format, "binary")
        self.assertEqual(mesh.header, "flange-608")
        self.assertEqual(mesh.triangle_count, 256)
        self.assertAlmostEqual(mesh.bbox.size_x, 50.0, places=3)
        self.assertAlmostEqual(mesh.bbox.size_y, 50.0, places=3)
        self.assertAlmostEqual(mesh.bbox.size_z, 12.0, places=3)
        self.assertTrue(mesh.manifold.is_watertight_manifold)
        self.assertEqual(mesh.manifold.open_edges, 0)
        self.assertEqual(mesh.manifold.non_manifold_edges, 0)
        self.assertEqual(mesh.manifold.degenerate_triangles, 0)

    def test_ascii_stl_roundtrip_and_manifold(self) -> None:
        tris = generate_mating_flange_triangles(
            outer_diameter_mm=40.0,
            bore_diameter_mm=16.0,
            height_mm=8.0,
            segments=16,
        )
        raw = encode_ascii_stl(tris, name="ascii_flange")
        mesh = parse_stl_bytes(raw)
        self.assertEqual(mesh.format, "ascii")
        self.assertEqual(mesh.header, "ascii_flange")
        self.assertEqual(mesh.triangle_count, 128)
        self.assertAlmostEqual(mesh.bbox.size_x, 40.0, places=3)
        self.assertAlmostEqual(mesh.bbox.size_z, 8.0, places=3)
        self.assertTrue(mesh.manifold.is_watertight_manifold)

    def test_binary_stl_starting_with_solid_header_not_misclassified(self) -> None:
        tris = generate_mating_flange_triangles(segments=12)
        raw = encode_binary_stl(tris, header="solid binary_header_trap")
        self.assertTrue(raw.startswith(b"solid "))
        mesh = parse_stl_bytes(raw)
        self.assertEqual(mesh.format, "binary")
        self.assertEqual(mesh.triangle_count, 96)
        self.assertTrue(mesh.manifold.is_watertight_manifold)

    def test_seam_tear_detected_as_open_edges(self) -> None:
        tris = generate_mating_flange_triangles(segments=24, seam_tear_triangles=2)
        mesh = parse_stl_bytes(encode_binary_stl(tris))
        self.assertFalse(mesh.manifold.is_watertight_manifold)
        self.assertEqual(mesh.manifold.open_edges, 4)

    def test_inverted_normal_detected_as_non_manifold(self) -> None:
        tris = list(generate_mating_flange_triangles(segments=12))
        bad = tris[0]
        # Reverse winding of one facet so its directed half-edges collide with neighbors
        tris[0] = Triangle(normal=bad.normal, v0=bad.v0, v1=bad.v2, v2=bad.v1)
        mesh = parse_stl_bytes(encode_binary_stl(tris))
        self.assertFalse(mesh.manifold.is_watertight_manifold)
        self.assertGreater(mesh.manifold.non_manifold_edges, 0)

    def test_malformed_stl_raises_stl_format_error(self) -> None:
        with self.assertRaises(StlFormatError):
            parse_stl_bytes(b"")
        with self.assertRaises(StlFormatError):
            parse_stl_bytes(b"not-a-valid-stl")
        with self.assertRaises(StlFormatError):
            parse_stl_bytes(b"solid broken\n  facet normal 0 0 1\n")


class DatumLockContractTests(unittest.TestCase):
    def _flange_contract(self) -> DatumContract:
        return DatumContract(
            part_name="bearing-housing-608",
            require_manifold=True,
            max_open_edges=0,
            weld_tol_mm=1e-4,
            bbox_target_mm=(50.0, 50.0, 12.0),
            bbox_tol_mm=0.05,
            zones=(
                DatumZone(
                    name="bearing-socket",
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
                    name="base-datum-plane",
                    kind="plane",
                    axis="z",
                    nominal_position_mm=0.0,
                    capture_band_mm=0.5,
                    max_drift_mm=0.001,
                    min_vertex_count=16,
                ),
                DatumZone(
                    name="cardinal-lock-vertices",
                    kind="locked_vertices",
                    max_drift_mm=0.001,
                    locked_points=(
                        (11.0, 0.0, 0.0),
                        (0.0, 11.0, 0.0),
                        (-11.0, 0.0, 12.0),
                        (0.0, -11.0, 12.0),
                    ),
                ),
            ),
        )

    def test_zero_drift_flange_passes_all_zones(self) -> None:
        tris = generate_mating_flange_triangles(
            outer_diameter_mm=50.0,
            bore_diameter_mm=22.0,
            height_mm=12.0,
            segments=32,
        )
        mesh = parse_stl_bytes(encode_binary_stl(tris))
        report = check_datum_lock(mesh, self._flange_contract())
        self.assertTrue(report.passed, msg=f"Unexpected violations: {report.violations}")
        self.assertEqual(len(report.violations), 0)
        bore_zone = report.zone_results[0]
        self.assertIsNotNone(bore_zone.drift_mm)
        assert bore_zone.drift_mm is not None
        self.assertLess(abs(bore_zone.drift_mm), 0.001)

    def test_catmull_clark_1_24mm_socket_shrinkage_caught(self) -> None:
        tris = generate_mating_flange_triangles(
            outer_diameter_mm=50.0,
            bore_diameter_mm=20.76,  # -1.24 mm shrinkage
            height_mm=12.0,
            segments=32,
            seam_tear_triangles=2,
        )
        mesh = parse_stl_bytes(encode_binary_stl(tris))
        report = check_datum_lock(mesh, self._flange_contract())
        self.assertFalse(report.passed)
        bore_zone = report.zone_results[0]
        self.assertFalse(bore_zone.passed)
        assert bore_zone.drift_mm is not None
        self.assertAlmostEqual(bore_zone.drift_mm, -1.24, places=2)
        self.assertTrue(any("OPEN_EDGES" in v for v in report.violations))
        self.assertTrue(any("ZONE_DRIFT[bearing-socket]" in v for v in report.violations))
        self.assertTrue(any("ZONE_DRIFT[cardinal-lock-vertices]" in v for v in report.violations))


class FusionAuditTests(unittest.TestCase):
    def test_fusion_10x_and_0_1x_unit_scale_traps(self) -> None:
        res_10x = check_unit_scale(
            declared_units="cm",
            expected_units="mm",
            actual_dims_mm=(500.0, 500.0, 120.0),
            expected_dims_mm=(50.0, 50.0, 12.0),
        )
        self.assertFalse(res_10x.passed)
        self.assertTrue(any("UNIT_SCALE_CM_EXPORT" in v for v in res_10x.violations))
        self.assertTrue(any("UNIT_SCALE_10X" in v for v in res_10x.violations))

        res_01x = check_unit_scale(
            declared_units="mm",
            expected_units="mm",
            actual_dims_mm=(5.0, 5.0, 1.2),
            expected_dims_mm=(50.0, 50.0, 12.0),
        )
        self.assertFalse(res_01x.passed)
        self.assertTrue(any("UNIT_SCALE_0_1X" in v for v in res_01x.violations))

    def test_cosmetic_thread_is_modeled_false_rejected(self) -> None:
        res = validate_metric_thread(
            designation="M12x1.75",
            role="internal",
            tolerance_class="6H",
            is_modeled=False,
            radial_clearance_mm=0.18,
            name="bolt-hole",
        )
        self.assertFalse(res.passed)
        self.assertTrue(any("UNMODELED_THREAD" in v for v in res.violations))

    def test_m8_to_m48_valid_threads_and_clearance_bounds(self) -> None:
        # Every standard size M8..M48 coarse pitch passes at 0.20 mm clearance
        for nominal, (coarse_pitch, _fines) in METRIC_THREAD_TABLE.items():
            ext = validate_metric_thread(
                designation=f"M{nominal}",
                role="external",
                tolerance_class="6g",
                is_modeled=True,
                radial_clearance_mm=0.20,
                layer_height_mm=0.20,
            )
            self.assertTrue(ext.passed, msg=f"M{nominal} external failed: {ext.violations}")
            self.assertAlmostEqual(ext.pitch_mm, coarse_pitch)

        # Too tight (0.04 mm seizes on FDM)
        tight = validate_metric_thread(
            designation="M20x2.5",
            role="external",
            tolerance_class="6g",
            is_modeled=True,
            radial_clearance_mm=0.04,
        )
        self.assertFalse(tight.passed)
        self.assertTrue(any("CLEARANCE_TOO_TIGHT" in v for v in tight.violations))

        # Too loose (0.50 mm strips flank shear engagement)
        loose = validate_metric_thread(
            designation="M8x1.25",
            role="internal",
            tolerance_class="6H",
            is_modeled=True,
            radial_clearance_mm=0.50,
        )
        self.assertFalse(loose.passed)
        self.assertTrue(any("CLEARANCE_TOO_LOOSE" in v for v in loose.violations))

        # Coarse layer height relative to fine pitch
        coarse_layer = validate_metric_thread(
            designation="M8x0.75",
            role="external",
            tolerance_class="6g",
            is_modeled=True,
            radial_clearance_mm=0.14,
            layer_height_mm=0.28,
        )
        self.assertFalse(coarse_layer.passed)
        self.assertTrue(any("LAYER_HEIGHT_TOO_COARSE" in v for v in coarse_layer.violations))

    def test_out_of_range_and_mismatched_class_rejected(self) -> None:
        with self.assertRaises(ValueError):
            parse_metric_designation("M4")
        with self.assertRaises(ValueError):
            parse_metric_designation("M64")

        mismatch = validate_metric_thread(
            designation="M16x2.0",
            role="external",
            tolerance_class="6H",
            is_modeled=True,
            radial_clearance_mm=0.20,
        )
        self.assertFalse(mismatch.passed)
        self.assertTrue(any("CLASS_ROLE_MISMATCH" in v for v in mismatch.violations))

    def test_full_fusion_manifest_audit_pass_and_fail(self) -> None:
        good_manifest = {
            "part_name": "spindle-cap",
            "units": "mm",
            "expected_units": "mm",
            "actual_dims_mm": [50.0, 50.0, 12.0],
            "expected_dims_mm": [50.0, 50.0, 12.0],
            "layer_height_mm": 0.16,
            "threads": [
                {
                    "name": "cap-thread",
                    "designation": "M48x5.0",
                    "role": "internal",
                    "class": "6H",
                    "isModeled": True,
                    "radial_clearance_mm": 0.22,
                }
            ],
        }
        good_report = audit_fusion_manifest(good_manifest)
        self.assertTrue(good_report.passed, msg=f"Unexpected: {good_report.violations}")

        bad_manifest = dict(good_manifest, units="cm", actual_dims_mm=[500.0, 500.0, 120.0])
        bad_report = audit_fusion_manifest(bad_manifest)
        self.assertFalse(bad_report.passed)
        self.assertGreaterEqual(len(bad_report.violations), 4)


class CliIntegrationTests(unittest.TestCase):
    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            code = main(argv)
        return code, out_buf.getvalue(), err_buf.getvalue()

    def test_cli_stl_check_and_datum_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            stl_path = write_binary_stl(
                tmp_dir / "part.stl",
                generate_mating_flange_triangles(
                    outer_diameter_mm=50.0, bore_diameter_mm=22.0, height_mm=12.0, segments=24
                ),
            )
            contract_path = tmp_dir / "contract.json"
            contract_path.write_text(
                json.dumps(
                    {
                        "part_name": "cli-flange",
                        "require_manifold": True,
                        "bbox_target_mm": [50.0, 50.0, 12.0],
                        "zones": [
                            {
                                "name": "bore",
                                "kind": "cylindrical_bore",
                                "nominal_diameter_mm": 22.0,
                                "max_drift_mm": 0.005,
                                "min_vertex_count": 12,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            rc1, out1, _ = self._run_cli(["stl-check", str(stl_path), "--json"])
            self.assertEqual(rc1, 0)
            self.assertTrue(json.loads(out1)["passed"])

            rc2, out2, _ = self._run_cli(
                ["datum-lock", str(stl_path), "--contract", str(contract_path), "--json"]
            )
            self.assertEqual(rc2, 0)
            self.assertTrue(json.loads(out2)["passed"])

    def test_cli_thread_check_single_and_cosmetic_rejection(self) -> None:
        rc_ok, out_ok, _ = self._run_cli(
            ["thread-check", "--spec", "M16x2.0", "--role", "external", "--clearance", "0.18", "--json"]
        )
        self.assertEqual(rc_ok, 0)
        self.assertTrue(json.loads(out_ok)["passed"])

        rc_bad, out_bad, _ = self._run_cli(
            [
                "thread-check",
                "--spec",
                "M16x2.0",
                "--role",
                "external",
                "--clearance",
                "0.18",
                "--cosmetic",
                "--json",
            ]
        )
        self.assertEqual(rc_bad, 2)
        self.assertFalse(json.loads(out_bad)["passed"])

    def test_cli_demo_runs_fast_and_catches_all_defects(self) -> None:
        result = run_demo()
        self.assertTrue(result["demo_verified"])
        self.assertTrue(result["locked_flange"]["passed"])
        self.assertFalse(result["catmull_clark_bad_flange"]["passed"])
        self.assertFalse(result["fusion_trap_manifest"]["passed"])
        self.assertLess(result["elapsed_ms"], 50.0)

        rc, out, err = self._run_cli(["demo", "--json"])
        self.assertEqual(rc, 0, msg=err)
        payload = json.loads(out)
        self.assertTrue(payload["demo_verified"])


if __name__ == "__main__":
    unittest.main()
