# Eiffel union and export regression

`source.py` is the original 128-node 150 mm tower; `manifest.json` is its
6.29.5 accepted delivery, with machine-local paths redacted for publication.
Preserve the source geometry and recorded hashes. The native control copy is
an external binary fixture; pass its location to `live_export_benchmark.py`
with `--source`.

SHA-256: `eb6e6deeb16a39f3735b9b799ea448e79eff8fc4cfda1c43ef4cd7481627cbe0`.
Original revision: `48e0512862f0f1e5b5e562e420a9ae3da4314011f23a66f2262fbf8d5bbaaff3`.
1 body, 1,292 native faces, 186,152 STL triangles, no mesh repair.

`live_union_regression.py` derives platform-first, supports-first and reversed
lower-tower inputs from this exact source; it never overwrites the fixture.
`live_export_benchmark.py` verifies the control hash and works on a new copy.

The 186,152 triangles and the 185.1 seconds of tessellation reads of this manifest come from
the per-facet ITessellation reader, removed in 6.34. Since 6.34 SolidWorks tessellates the body
itself (one 3MF of the part): 185,344 triangles at 0.02 mm and 10 degrees in 7.3-7.7 seconds on
SW2026 SP2.1 (29.11.2026), the whole `export_model` in 24.3 seconds, strict validation passed. The facet count is therefore no longer
fixed by this fixture; `live_export_benchmark.py` checks the backend and the strict acceptance.
