# The estimator

An estimator is the required part of an [engine](index.md). To ReflectorBase it
is a black box that takes SNR observations and produces estimates.

This page describes only the outside of the box: what ReflectorBase gives an
estimator and what the default viewer reads back. How an estimator works inside
is documented on its own engine's page, for example
[live-invsnr-demo](live-invsnr-demo.md).

```{note}
This is version 1 of the engine contract. It is a draft and names may change
before a first stable release.
```

ReflectorBase starts an estimator as a process, gives it a station and a place
to write, and reads only the files described here.

## What it is given

### Environment

| variable | value |
| --- | --- |
| `REFL_CODE` | gnssrefl's data folder, holding the SNR files and station files |
| `EXE`, `ORBITS` | gnssrefl's folders for executables and orbits |
| `OPENBLAS_NUM_THREADS`, `OMP_NUM_THREADS`, `MKL_NUM_THREADS` | `1` |

### SNR files

The estimator reads the station's SNR rows itself, from gnssrefl's files:

    $REFL_CODE/<yyyy>/snr/<station>/<station><doy>0.<yy>.snr66        an archive day
    $REFL_CODE/<yyyy>/snr/<station>/<station><doy>0.<yy>.snr66.rt     the day stream2snr is writing

Either may be gzipped. A row is a satellite, its elevation and azimuth in
degrees, the GPS second of the day, the elevation rate, and the signal strengths
in dB-Hz, as gnssrefl documents. The `.rt` file grows while the estimator reads
it, and its last line may be incomplete.

### Commands

To follow a station live:

    <live> <station> --output-dir <run directory> [--resume-from <checkpoint>] --debug

To replay days, which a bootstrap does:

    <replay> <station> <year> <doy> -doy_end <doy> [-year_end <year>]
             [--latitude <deg> --longitude <deg>] --allow-missing --debug
             --output-dir <run directory> [--resume]

- The live command runs until it is sent `SIGTERM`, and has 30 seconds to exit.
- Exit code 0 means it stopped as asked. Anything else is a failure, and the
  last line it wrote to stderr is shown on the page.
- Its stderr is kept in `engine.log` in the run directory.

## What it writes

Everything goes in the run directory. Record streams end in `.jsonl`: one JSON
object per line, only ever appended to. Each record has this shape:

```json
{"kind": "tide_estimate", "event_time_ns": 1795925100000000000, "data": {}}
```

`event_time_ns` is Unix time in nanoseconds. Frequencies are gnssrefl's codes
(1, 20, 5, 101, 102, 201 and so on).

### run_metadata.json (required)

Written when the estimator starts and again as days pass.

| key | meaning |
| --- | --- |
| `station` | the station |
| `start_day`, `end_day` | `[year, day of year]` of the first and last day in the run |
| `finished_at_utc` | set when the estimator exits, null while it runs |
| `config.output_interval_sec` | seconds between publishes |
| `config.min_elevation_deg`, `config.max_elevation_deg` | the elevations it uses |

### tide_estimates.jsonl (required)

One record at every publish.

`tide_estimate`, when there is an estimate:

| key in `data` | meaning |
| --- | --- |
| `reflector_height_m` | the nowcast: the reflector height at `event_time_ns` |
| `lagged` | lagged estimates, each `[unix seconds, reflector height in metres]` |
| `nowcast_track_signals` | the `[track, frequency]` pairs that fed this estimate |
| `eligible_track_signals` | the `[track, frequency]` pairs the engine would feed on |

`tide_estimate_unavailable`, when there is none:

| key in `data` | meaning |
| --- | --- |
| `reason` | why, in a few words; shown on the page |
| `eligible_track_signals` | as above |

The viewer draws the water level as the negated reflector height. It shows a
band of a satellite green when its pair is in either list and red otherwise.

### arc_estimates.jsonl (optional)

One `arc_estimate` record for each arc, written once.

| key in `data` | meaning |
| --- | --- |
| `path_id`, `frequency` | the track and signal the arc is on |
| `median_observation_time_ns` | the middle of the arc |
| `reflector_height_m` | the arc's own height |
| `accepted` | whether the engine used the arc |
| `reason` | why not, in a few words |
| `peak_to_noise` | the strength of the arc's spectral peak |

### paths.json (optional)

The engine's tracks, rewritten whole when it changes. Without it the viewer
cannot name a track's satellite.

```json
{"station": "spby", "paths": [{"path_id": 212, "satellite": 212, "constellation": "E", "mean_azimuth_deg": 60.7}]}
```

### status.jsonl (optional)

One `replay_status` record at the end of each day. The viewer reads
`data.live.rows_read`, `data.live.rows_decimated` and `data.live.decimate_sec`
to say whether rows are being thinned away.

### checkpoint.json.gz and checkpoints/ (required for a bootstrap)

Whatever the estimator needs to resume, gzipped JSON. ReflectorBase reads one
thing from it and treats the rest as private:

```json
{"cursor": {"event_time_ns": 1795925100000000000}}
```

A replay also writes `checkpoints/<year>_<doy>.json.gz` at the end of each day,
which is how a bootstrap's progress is counted.
