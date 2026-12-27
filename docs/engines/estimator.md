# The estimator

An estimator is the required part of an [engine](index.md). To ReflectorBase it
is a black box that takes SNR observations and produces estimates.

This page describes only the outside of the box: what ReflectorBase gives an
estimator, what ReflectorBase reads back whatever the product, and what the
default viewer reads back from a water level engine. How an estimator works inside
is documented on its own engine's page, for example
[gnssrefl-invsnr-rt](gnssrefl-invsnr-rt.md).

```{note}
This is version 3 of the engine contract. Version 2 required every engine to
write `tide_estimates.jsonl`; version 3 requires it only of an engine that uses
the default viewer, and adds the engine's name to `run_metadata.json`. A version
2 engine follows version 3 as it is. It is a draft and names may change
before a first stable release.
```

ReflectorBase starts an estimator as a process, gives it a station and a place
to write, feeds it SNR rows on its standard input, and reads only the files
described here.

## What it is given

### Environment

| variable | value |
| --- | --- |
| `REFL_CODE` | gnssrefl's data folder, where an engine finds any station file it asks for, such as an `invsnr` input file |
| `EXE`, `ORBITS` | gnssrefl's folders for executables and orbits |
| `OPENBLAS_NUM_THREADS`, `OMP_NUM_THREADS`, `MKL_NUM_THREADS` | `1` |
| `REFLECTORBASE_SAVE_AUTO_MASK` | `1` when a bootstrap was started with *Save auto mask updates to station config file*; an engine that finds a station's mask itself, and says so with `"auto_mask": true` in its `engine.json`, then writes what it finds to the station's `invsnr` input file. Unset otherwise, and never set for a replay |

### The stream

The estimator reads its station's SNR observations as lines on standard input.
It never opens an SNR file: ReflectorBase reads gnssrefl's files, both archive
days and the day `stream2snr` is still writing, and sends their rows in time
order.

A row line has eleven fields:

    <time> <satellite> <elevation> <azimuth> <elevation rate> <S6> <S1> <S2> <S5> <S7> <S8>

| field | meaning |
| --- | --- |
| time | UTC, in Unix seconds |
| satellite | gnssrefl's number: 1 to 32 GPS, 101 on GLONASS, 201 on Galileo, 301 on BeiDou |
| elevation, azimuth | degrees |
| elevation rate | degrees per second |
| S6 S1 S2 S5 S7 S8 | signal strengths in dB-Hz, in SNR file order; 0 where a signal is absent |

A tick line carries only the time, and is sent every 30 seconds while no row
arrives, so that an estimator can tell a quiet stream from being stopped:

    time <time>

What an estimator can rely on:

- Rows never go back in time, and no satellite appears twice at one instant.
- Every instant sent is whole: all of its rows arrive before any later row.
- An estimator that reads only its input cannot use data from its own future,
  because no later row has been sent yet.
- The input ends when there is nothing more to feed. The estimator then writes
  its last checkpoint and exits.

### The command

    <run> <station> --output-dir <run directory> [--resume-from <checkpoint>]

The same command serves a bootstrap, a replay and live streaming. They differ
only in what is fed: a bootstrap or a replay feeds finished days and ends the
input; live streaming keeps feeding as rows arrive.

- A live estimator runs until its input ends or it is sent `SIGTERM`, and has 30
  seconds to exit.
- Exit code 0 means it stopped as asked. Anything else is a failure, and the
  last line it wrote to stderr is shown on the page.
- Its stderr is kept in `engine.log` in the run directory.

### Starting again

When an estimator is started on a run directory that already has a checkpoint,
ReflectorBase feeds it rows from the checkpoint's cursor on, less the
`history_hours` the engine asks for. The estimator must not publish again for
instants at or before its cursor.

## What it writes

Everything goes in the run directory. ReflectorBase itself reads two things from
it, whatever the engine estimates: `run_metadata.json` and the checkpoints.
Everything else is between the estimator and the viewer that presents it.

Record streams end in `.jsonl`: one JSON object per line, only ever appended to.
Each record has this shape:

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
| `engine.name` | the engine's name, as in its `engine.json`; a run is resumed only by the engine it names |
| `start_day`, `end_day` | `[year, day of year]` of the first and last day in the run |
| `finished_at_utc` | set when the estimator exits, null while it runs |
| `config.output_interval_sec` | seconds between publishes |
| `config.min_elevation_deg`, `config.max_elevation_deg` | the elevations it uses |

The two elevations are read by the default viewer alone.

### checkpoint.json.gz and checkpoints/ (required for a bootstrap)

Whatever the estimator needs to resume, gzipped JSON. ReflectorBase reads one
thing from it and treats the rest as private:

```json
{"cursor": {"event_time_ns": 1795925100000000000}}
```

An estimator also writes `checkpoints/<year>_<doy>.json.gz` at the end of each
UTC day, which is how a bootstrap's progress is counted.

## What the default viewer reads

These are the files of a water level engine that uses the default viewer. An
engine with a viewer of its own writes whatever that viewer reads instead.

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
{"station": "spby", "paths": [{"path_id": 41, "satellite": 212, "constellation": "E", "direction": "rising", "mean_azimuth_deg": 60.7}]}
```

### status.jsonl (optional)

One `replay_status` record at the end of each day. The viewer reads
`data.live.rows_read`, `data.live.rows_decimated` and `data.live.decimate_sec`
to say whether rows are being thinned away.
