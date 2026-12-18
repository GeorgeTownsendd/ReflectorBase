# Usage

## Installing

ReflectorBase needs Python 3.11 or later.

    pip install reflectorbase

This also installs gnssrefl. To work on ReflectorBase itself, install it from a
clone instead:

    git clone https://github.com/GeorgeTownsendd/ReflectorBase
    cd ReflectorBase
    python3 -m venv venv
    source venv/bin/activate
    pip install -e .

The first time a station is started, ReflectorBase fetches the two programs
gnssrefl needs to read RINEX archives, `CRX2RNX` and `gfzrnx`, into
`data/refl_code/exe/` of the working folder. `CRX2RNX` is compiled, so a C
compiler such as `gcc` must be installed. If that fails the page says so, and
the programs can be put there by hand, as
[gnssrefl's installation page](https://gnssrefl.readthedocs.io/en/latest/pages/README_install.html)
describes.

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
before one will stream: give ReflectorBase your caster login, once for all
stations.

The stations stream from Geoscience Australia's NTRIP caster, which needs a free
account. Put the login in gnssrefl's
[`stream2snr`](https://gnssrefl.readthedocs.io/en/latest/api/gnssrefl.stream2snr_cl.html)
streams file, which you create at `data/refl_code/input/stream2snr.json` (make
the folder if it is not there yet):

```json
{
  "casters": {
    "ntrip.data.gnss.ga.gov.au": {"user": "me", "password": "secret"}
  }
}
```

Keep the file readable only by you (`chmod 600`).

**Then start it.** Open the live page and choose the station. A station that
has not run before is bootstrapped first: press *low rate* beside *bootstrap*,
and ReflectorBase downloads the last days of the station's archive, replays
them through the engine so it starts with a settled estimate, and then streams.
The slider beside the button sets how many days. This takes a few minutes. A
station that has been bootstrapped is started with *start streaming*. If the
login is missing, the page says so.

The first time a station starts, ReflectorBase writes its gnssrefl station files
under `data/refl_code/input/<station>/`. The default `gnssrefl-invsnr-rt` engine reads
the `invsnr` input file among them (or automatically discovers water-facing
azimuth and elevation limits when `azilims` is still `[0, 360]`); see
[gnssrefl-invsnr-rt](engines/gnssrefl-invsnr-rt.md).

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

To add a station by hand, copy an entry in the product's list and change its
`code`, `name`, `igs`, `lat`, `lon`, and `ntrip.mountpoint`. To stream from
another NTRIP caster, set `ntrip.caster` to that caster's name and list its
credentials under `casters` in `stream2snr.json`.

## Soil moisture

The soil moisture demo engine is chosen when the server is started:

    REFLECTORBASE_ENGINE=soilmoisture-demo reflectorbase serve

Open the live page, choose `mchl` and press *low rate* beside *bootstrap*. The
engine asks for a year of archive, which is downloaded once and then replayed
in a few minutes, and the station streams when that is done.
[soilmoisture-demo](engines/soilmoisture-demo.md) describes what it shows.
