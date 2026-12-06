# Agent Instructions (`datumlock`)

1. Keep `datumlock` pure Python 3.11+ stdlib (`dependencies = []`) and `mypy --strict` clean. No `numpy`, `trimesh`, or binary C extensions.
2. Never trust visual renders or cosmetic CAD flags (`isModeled: false`) over raw `.stl` bytes and explicit dimensional checks.
3. Verify `python3 -B -m unittest discover -s tests -v`, `python3 -B -m datumlock demo`, `mypy --strict datumlock tests`, and hygiene checks (`0` findings) before completing work.
