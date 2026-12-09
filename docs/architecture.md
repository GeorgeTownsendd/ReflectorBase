# Architecture

ReflectorBase is built in three layers. Each one uses the layer below it and
knows nothing of the layer above.

![gnssrefl at the base, ReflectorBase on top of it, and engines on top of ReflectorBase](_static/architecture.svg)

## Layer 1: gnssrefl

[gnssrefl](https://github.com/kristinemlarson/gnssrefl) is the GNSS
interferometric reflectometry package everything here stands on. ReflectorBase
adds no file format of its own where gnssrefl already has one.

- `stream2snr` joins an NTRIP caster and writes each station's SNR file as the
  data arrives.
- `rinex2snr` makes SNR files from archived RINEX, with the orbits it needs.
- The SNR file, the station JSON, the `invsnr` input file and the tables of
  signals and wavelengths are all gnssrefl's.

## Layer 2: ReflectorBase

ReflectorBase manages NTRIP streams and engines, and shows what the engines
publish. It does not estimate anything itself.

- **Streams and engines.** It keeps the list of stations, starts one
  `stream2snr` for all of them, starts an engine for each, and restarts what
  stops.
- **Run directories.** Each station's engine writes what it publishes into a run
  directory. That directory is the whole interface between an engine and the
  rest.
- **Stations.** One list for each product an engine can estimate, in
  `reflectorbase/stations/`. The instance shows the list of its engine's product.
- **Frame and default viewer.** The station map and the live page with its
  controls, which every engine is shown in, and below them the default viewer:
  the water level beside the tide gauge, the arcs, the tracks and where their
  reflections fall.

## Layer 3: an engine

An engine turns SNR rows into estimates of one product, water level or soil
moisture. A ReflectorBase instance runs one engine. An engine is a folder with
two parts:

- an **estimator**, which is required: it reads SNR rows and writes a run
  directory;
- a **viewer**, shown on the live page. A water level engine may leave it out
  and use the default viewer; any other engine brings its own.

Three engines exist today.

| engine | product | estimator | viewer | where |
| --- | --- | --- | --- | --- |
| [gnssrefl-invsnr-rt](engines/gnssrefl-invsnr-rt.md) | water level | thin adapter for `gnssrefl.invsnr_rt` (Kalman filter with auto-masking) | none, it uses the default viewer | packaged in `reflectorbase/engines/` |
| [soilmoisture-demo](engines/soilmoisture-demo.md) | soil moisture | the phase of every GPS L2C arc against a year of its track | its own | packaged in `reflectorbase/engines/` |
| ReflectorGraph | water level | a real-time estimator that keeps its own state between publishes | its own panels below the default viewer | in development, not yet public |

See [The engine folder](engines/folder.md) for how an engine is laid out and
[The estimator](engines/estimator.md) for what one reads and writes.
