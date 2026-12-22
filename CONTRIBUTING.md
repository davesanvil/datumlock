# Contributing

The most useful report is a part that `datumlock` passed and that didn't fit, or a good part it refused.

Run these before you open a pull request:

```bash
python3 -B -m unittest discover -s tests -v
python3 -B -m datumlock demo
mypy --strict datumlock tests
```

- Python 3.11 or newer, standard library only.
- Trust the bytes of the `.stl`, never a render or a flag in the CAD file.
- Bring a test for both the part that passes and the part that fails.
- Use a GitHub noreply address, and leave out co-author and generator trailers.
