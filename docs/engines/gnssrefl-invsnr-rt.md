# Built-in engine: gnssrefl-invsnr-rt

`gnssrefl-invsnr-rt` is the default water-level engine packaged under
`reflectorbase/engines/gnssrefl-invsnr-rt/`. It is a thin adapter around
`gnssrefl.invsnr_rt` (Strandberg et al., 2019) and `gnssrefl.auto_mask`.

## How it works

All filtering, live arc tracking (`gnssrefl.extract_arcs.LiveArcs`),
refraction, and automatic masking live in `gnssrefl`. The ReflectorBase adapter
reads SNR rows from standard input, passes them to `gnssrefl.invsnr_rt.Estimator`,
and writes ReflectorBase's run-directory outputs (`tide_estimates.jsonl`,
`arc_estimates.jsonl`, `paths.json`, `status.jsonl`, `run_metadata.json`, and
`checkpoint.json.gz`).

- **Publish cadence:** every 2 minutes (nowcast and 2-hour lagged estimate).
- **Bootstrap:** `bootstrap_days` is 7 so a fresh station can lock onto the tide
  and learn its mask before live monitoring.
- **Viewer:** uses the built-in default water-level viewer.

## Station configuration

`gnssrefl-invsnr-rt` reads the station's `invsnr` input file at
`$REFL_CODE/input/<station>/invsnr/<station>.inv.json` (with legacy fallbacks
via `gnssrefl.utils.FileManagement.find_invsnr_json()`). When no file exists or
`azilims` is still the unconfigured `[0, 360]` default, `AutoMaskController`
discovers `(rhlims, elvlims, azilims)` automatically from the stream.

`azilims` holds one azimuth region or two, such as `[40, 120, 200, 310]`. A
region that runs through north is given with its larger azimuth first:
`[240, 80]`. `knot_space` is the spacing of the spline's nodes in hours, 3 if
not given.
