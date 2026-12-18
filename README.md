# ReflectorBase

**Live environmental sensing from GNSS stations, built on [gnssrefl](https://github.com/kristinemlarson/gnssrefl).**

Ordinary geodetic GNSS receivers pick up signals bouncing off the water, soil, or snow around them. GNSS interferometric reflectometry (GNSS-IR) turns that interference into measurements of the surrounding environment.

ReflectorBase handles the live machinery around GNSS-IR: it streams real-time SNR data from an NTRIP caster, replays historical archives when an estimator needs a warm start, supervises pluggable estimation engines, and serves a web viewer for monitoring stations in real time.

![ReflectorBase live viewer](https://raw.githubusercontent.com/GeorgeTownsendd/ReflectorBase/master/docs/_static/live-viewer.webp)

> **Status:** Under active development. Expect APIs to change.

## How it works

ReflectorBase is split into three layers, each unaware of the layer above it:

```text
NTRIP caster / RINEX archive
            │
       [ gnssrefl ]        stream2snr, rinex2snr, SNR & station files
            │
    [ ReflectorBase ]      stream manager, archive bootstrap, run dirs, web UI
            │
       [ Engine ]          pluggable estimator (SNR rows on stdin) + optional viewer
```

ReflectorBase does not run any geophysical estimation itself. It manages the streams, archives, and station UI, feeds time-ordered SNR rows to an **engine** over standard input, and displays whatever the engine writes to its run directory.

That split lets you swap or build new estimators without reimplementing NTRIP streaming, archive replay, or a dashboard: place an engine folder in `engines/<name>` inside your working folder and start the server with `REFLECTORBASE_ENGINE=<name>`.

## Included engines

Four engines ship with ReflectorBase under `reflectorbase/engines/`:

| Engine | Product | Method | Viewer |
| --- | --- | --- | --- |
| `gnssrefl-invsnr-rt` *(default)* | Water level | Thin adapter for `gnssrefl.invsnr_rt` (real-time Kalman filter water level with automatic azimuth/elevation masking) | Built-in default viewer: water level beside the nearest IOC tide gauge, arcs, satellite tracks, and first Fresnel zones |
| `soilmoisture-demo` | Soil moisture | GPS L2C phase shifts over a 1-year archive bootstrap | Custom viewer bundled with the engine |
| `gnssrefl-subdaily` | Water level | Batch passthrough to gnssrefl's `auto_mask`, `gnssir` and `subdaily`, run once the rows end; for benchmarks, not live use | None |
| `gnssrefl-vwc` | Soil moisture | Batch passthrough to gnssrefl's `gnssir`, `vwc_input`, `phase` and `vwc`, run once the rows end; for benchmarks, not live use | None |

For offline scientific analysis, use [gnssrefl](https://github.com/kristinemlarson/gnssrefl) directly.

## Quick start

Requires Python 3.11 or later.

### 1. Install

```bash
pip install reflectorbase
```

This also installs gnssrefl. The first time a station is started, ReflectorBase fetches the two programs gnssrefl needs to read RINEX archives, and compiles one of them (`CRX2RNX`), so a C compiler such as `gcc` must be installed.

### 2. Add your NTRIP caster credentials

The bundled demo stations stream from [Geoscience Australia's NTRIP caster](https://gnss.ga.gov.au) (free account required). Save your credentials once at `~/reflectorbase/data/refl_code/input/stream2snr.json` (`~/reflectorbase` is the default working folder; set `REFLECTORBASE_HOME` to keep data elsewhere):

```bash
mkdir -p ~/reflectorbase/data/refl_code/input
```

```json
{
  "casters": {
    "ntrip.data.gnss.ga.gov.au": {"user": "me", "password": "secret"}
  }
}
```

Restrict permissions on the file (`chmod 600 ~/reflectorbase/data/refl_code/input/stream2snr.json`).

### 3. Run the server

**Water level** (default engine, 25 coastal Australian stations):

```bash
reflectorbase serve
```

Open <http://127.0.0.1:8001/> and choose a station on the map. A station that has not run before is bootstrapped first: press **low rate** beside **bootstrap** to download and replay the last days of archive, which takes a few minutes, and the station streams when that is done. After that it is restarted with **start streaming**. `gnssrefl-invsnr-rt` reads the station's `invsnr` config at `~/reflectorbase/data/refl_code/input/<station>/invsnr/<station>.inv.json`, or automatically discovers the water-facing mask when no azimuth limits are configured.

**Soil moisture** (Mitchell, QLD, `mchl`):

```bash
REFLECTORBASE_ENGINE=soilmoisture-demo reflectorbase serve
```

Open <http://127.0.0.1:8001/>, select `mchl`, and press **low rate** beside **bootstrap** to download and replay a year of archive before handing over to the live stream.

## The Reflector suite

ReflectorBase is the foundation of a small set of GNSS-IR tools built around the same engine contract:

| Project | Role | Status |
| --- | --- | --- |
| **ReflectorBase** *(this repo)* | Management layer: NTRIP streaming, archive replay, engine supervision, and web viewer | Active development |
| **ReflectorGraph** | Graph-based real-time water level estimation engine with custom viewer panels | In development |
| **ReflectorBench** | Benchmarking and evaluation suite for comparing GNSS-IR engines | In development |

## Documentation

Full documentation is hosted at <https://reflectorbase.readthedocs.io>:

- [Architecture](https://reflectorbase.readthedocs.io/en/latest/architecture.html): the three-layer design and run-directory interface
- [Usage](https://reflectorbase.readthedocs.io/en/latest/usage.html): working folders, station lists, and configuration
- [Engines](https://reflectorbase.readthedocs.io/en/latest/engines/index.html): engine folder layout, estimator contract, and custom viewers
- Engine walkthroughs for [gnssrefl-invsnr-rt](https://reflectorbase.readthedocs.io/en/latest/engines/gnssrefl-invsnr-rt.html) and [soilmoisture-demo](https://reflectorbase.readthedocs.io/en/latest/engines/soilmoisture-demo.html)

## Acknowledgements

The Reflector suite is built on [gnssrefl](https://github.com/kristinemlarson/gnssrefl) by Kristine Larson. Station data, site metadata, and reference tide gauges come from [Geoscience Australia](https://gnss.ga.gov.au), [PSMSL](https://psmsl.org/data/gnssir/), and the [IOC Sea Level Station Monitoring Facility](https://www.ioc-sealevelmonitoring.org).

## Licence

GPL-3.0-or-later. See [LICENSE](LICENSE).
