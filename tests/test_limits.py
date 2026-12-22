import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from datumlock.cli import main
from datumlock.stl_datum import (
    DatumContract, DatumZone, StlFormatError, check_datum_lock, encode_ascii_stl,
    encode_binary_stl, generate_mating_flange_triangles, load_stl, parse_datum_contract,
    parse_stl_bytes,
)


class InputTests(unittest.TestCase):
    def test_complete_ascii_stream(self) -> None:
        good = generate_mating_flange_triangles()
        torn = generate_mating_flange_triangles(outer_diameter_mm=70, seam_tear_triangles=6)
        first = encode_ascii_stl(good, "part one")
        both = first + encode_ascii_stl(torn, "part two")
        mesh = parse_stl_bytes(both)
        self.assertEqual(mesh.triangle_count, len(good) + len(torn))
        self.assertEqual(mesh.bbox.size_x, 70)
        self.assertFalse(mesh.manifold.is_watertight_manifold)
        for suffix in (b"junk\n", b"solid extra\n", b"solid extra\nendsolid\n"):
            with self.assertRaises(StlFormatError):
                parse_stl_bytes(first + suffix)

    def test_limits(self) -> None:
        data = encode_binary_stl(generate_mating_flange_triangles())
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "part.stl"
            path.write_bytes(data)
            self.assertEqual(load_stl(path, max_bytes=len(data)).triangle_count, 256)
            with self.assertRaises(StlFormatError):
                load_stl(path, max_bytes=len(data) - 1)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["stl-check", str(path), "--max-bytes", "10"]), 1)
                ascii_data = encode_ascii_stl(generate_mating_flange_triangles())
                path.write_bytes(ascii_data.replace(b"vertex 25 ", b"vertex 1e308 ", 1))
                self.assertEqual(main(["stl-check", str(path)]), 1)
            with self.assertRaises(ValueError):
                parse_stl_bytes(data, weld_tol_mm=1e-320)

    def test_contract_schema(self) -> None:
        cases: list[dict[str, object]] = [{}, {"zones": []}, {"bbox_target_mm": [1, 2, 3], "zone": []},
                    {"zones": [{"name": "base", "kind": "plane", "drift_mm": 1}]},
                    {"bbox_target_mm": [1, 2, 1e308]}]
        for raw in cases:
            with self.assertRaises(ValueError):
                parse_datum_contract(raw)
        self.assertEqual(parse_datum_contract({"bbox_target_mm": [1, 2, 3]}).bbox_target_mm,
                         (1, 2, 3))

    def test_exclusion_and_coverage(self) -> None:
        valid = generate_mating_flange_triangles()
        bore = DatumZone("socket", "cylindrical_bore", nominal_diameter_mm=22,
                         search_radial_band_mm=1)
        contract = DatumContract("flange", zones=(bore,))
        self.assertTrue(check_datum_lock(parse_stl_bytes(encode_binary_stl(valid)), contract).passed)
        for diameter in (19, 25):
            other = generate_mating_flange_triangles(outer_diameter_mm=60, bore_diameter_mm=diameter)
            mesh = parse_stl_bytes(encode_binary_stl(valid + other))
            self.assertTrue(mesh.manifold.is_watertight_manifold)
            result = check_datum_lock(mesh, contract).zone_results[0]
            self.assertFalse(result.passed)
            self.assertGreater(result.matched_vertices, 8)
        sparse = parse_stl_bytes(encode_binary_stl(valid[:1]))
        self.assertFalse(check_datum_lock(sparse, contract).zone_results[0].passed)
        thin = generate_mating_flange_triangles(height_mm=0.8)
        plane = DatumZone("base", "plane", nominal_position_mm=0)
        self.assertFalse(check_datum_lock(parse_stl_bytes(encode_binary_stl(thin)),
                                         DatumContract("part", zones=(plane,))).passed)
