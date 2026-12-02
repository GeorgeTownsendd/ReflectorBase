# Usage

## Installing

<!--
Maintainer note, not shown on the rendered page.

ReflectorBase installs gnssrefl from the branch `reflectorbase-dev` of
https://github.com/GeorgeTownsendd/gnssrefl, pinned by commit in pyproject.toml.
That branch is upstream gnssrefl plus:
  1. stream2snr (pull request 454 on kristinemlarson/gnssrefl);
  2. invsnr looking for its input file where invsnr_input writes it;
  3. invsnr_input accepting an azimuth range that runs through north.

ReflectorBase needs only the first; it writes the invsnr input file itself.

When stream2snr is in a gnssrefl release:
  - replace the pin in pyproject.toml with that gnssrefl release;
  - remove the sentence below about installing gnssrefl from a branch;
  - link the stream2snr page of gnssrefl's own documentation where this page
    mentions the streams file;
  - ReflectorBase can then be published on PyPI, which does not accept a
    dependency on a git branch.

TODO: Wire up multi-caster support in reflectorbase/manage/live.py (gnssrefl's
stream2snr already supports multiple casters; read per-station caster config
instead of assuming GA's caster) and remove the single-caster caveat below.
-->

ReflectorBase needs Python 3.11 or later.

    git clone https://github.com/GeorgeTownsendd/ReflectorBase
    cd ReflectorBase
    python3 -m venv venv
    source venv/bin/activate
    pip install -e .

This also installs gnssrefl, from a branch that has `stream2snr` and two fixes
that are not yet in a gnssrefl release.

## Starting the server

With the environment active:

    reflectorbase serve

Then open <http://127.0.0.1:8001/>. `--host` and `--port` change where it
listens.

## The working folder

ReflectorBase keeps everything it downloads and writes in one working folder:
SNR files, orbits and station files under `data/refl_code/`, engine output
under `data/runs/`, and any engines you add under `engines/`. It is

- the folder named by `REFLECTORBASE_HOME`, if that is set;
- otherwise the checkout, when ReflectorBase runs from a git clone;
- otherwise `~/reflectorbase`.

`reflectorbase serve` prints it when it starts. Paths below are inside it.

## Starting a station

Every station on the map is ready to be streamed. You have to do one thing
before one will start: give ReflectorBase your caster login, once for all
stations.

The stations stream from Geoscience Australia's NTRIP caster, which needs a free
account. Put the login in gnssrefl's `stream2snr` streams file, which you create at
`data/refl_code/input/stream2snr.json`:

```json
{
  "casters": {
    "ntrip.data.gnss.ga.gov.au": {"user": "me", "password": "secret"}
  }
}
```

Keep the file readable only by you (`chmod 600`).

**Then start it.** Open the live page, choose the station and press
*start streaming*. If the login is missing, the page says so.

The first time a station starts, ReflectorBase writes its gnssrefl station files
under `data/refl_code/input/<station>/`. The `live-invsnr-demo` engine reads the
`invsnr` input file among them, which uses every azimuth at first. At most sites
some directions look over land, so edit its `azilims` to the azimuths that look
over water; [live-invsnr-demo](engines/live-invsnr-demo.md#the-invsnr-input-file)
explains each setting.

## Stations

The map shows the stations of the product the instance's engine estimates. Each
product has its own list in `reflectorbase/stations/`.

**Water level** (`water_level.json`): the GNSS-IR sites of
[PSMSL](https://psmsl.org/data/gnssir/) operated by Geoscience Australia that
its caster is streaming. To bring the list up to date, run:

    reflectorbase stations

Each station is compared with the nearest tide gauge of the IOC Sea Level
Station Monitoring Facility within 5 km, if there is one.

**Soil moisture** (`soil_moisture.json`): kept by hand. It lists Mitchell
(`mchl`), one of the
[soil moisture examples](https://gnssrefl.readthedocs.io/en/latest/use_cases/use_mchl.html)
in gnssrefl's documentation.

To add a station on Geoscience Australia's caster by hand, copy an entry in
the product's list and change its `code`, `name`, `igs`, `lat` and `lon`, and
its `ntrip.mountpoint`, which is the `igs` name with a zero after it. Stations
on another caster are not supported yet.

## Soil moisture

The soil moisture demo engine is chosen when the server is started:

    REFLECTORBASE_ENGINE=soilmoisture-demo reflectorbase serve

Open the live page, choose `mchl` and press *low rate* beside *bootstrap*. The
engine asks for a year of archive, which is downloaded once and then replayed
in a few minutes, and the station streams when that is done.
[soilmoisture-demo](engines/soilmoisture-demo.md) describes what it shows.
