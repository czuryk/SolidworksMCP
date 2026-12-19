# Testing and known limits

[Project overview](../README.md)

## Unit and regression tests

The deterministic unit and regression suite runs without SOLIDWORKS: COM is replaced by fakes.

```powershell
python -m unittest discover -s tests -p "test_*.py"
```

The 6.46.0rc65 snapshot passed all **2,369** unit and regression tests on December 20, 2026.

To check the documentation against the server without CAD:

```powershell
python scripts/generate_tool_docs.py --check
python tests/check_skill_docs.py --skill skills/solidworks-mcp
```

## Live tests

`tests/live_*.py` are opt-in checks on a running SOLIDWORKS session. The module docstring of each test gives its
command line. They need an open, idle session and new output paths that do not exist yet:

```powershell
python tests/live_shape_program.py --output C:/Tests/NativeShape.SLDPRT --observe --report C:/Tests/native.json
python tests/live_shape_mcp.py --output C:/Tests/McpShape.SLDPRT --report C:/Tests/mcp.json
```

- Run one live test at a time, and not together with the unit suite or a working MCP server: they share the session
  files in `%LOCALAPPDATA%\SolidworksMCP`.
- `tests/live_restart_stuck.py` and `tests/live_restart_woken.py` end SOLIDWORKS on purpose: run them only with
  nothing else open.
- The optional model weights have checks of their own: `tests/live_optional_models.py --output-dir <folder>` and
  `tests/live_lineart_models.py --model-dir <folder> --report <file>`.

## Known limits

- The unit suite and the live tests do not replace a live run on another SOLIDWORKS major version: standard
  planes, planar faces, sketch activation, view recovery, features, transactions, vectorization and export depend
  on the version.
- SOLIDWORKS keeps memory from every rebuild, and long build sessions grow to tens of gigabytes. Save and restart
  between completed jobs when the server warns; it restarts SOLIDWORKS itself before a build above half the
  physical memory when at most one document is open. Never restart inside active CAD work.
- STL bytes can differ between sessions and after edit and revert (local triangulation). Strict acceptance still
  passes; binary determinism is not promised.
- Every version is a release candidate; none is promoted to a stable release.
