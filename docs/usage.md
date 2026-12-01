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

When all three are in a gnssrefl release:
  - replace the pin in pyproject.toml with that gnssrefl release;
  - remove the sentence below about installing gnssrefl from a branch;
  - link the stream2snr page of gnssrefl's own documentation where this page
    mentions the streams file;
  - in docs/engines/live-invsnr-demo.md, drop the caveat that a released
    gnssrefl may refuse an azimuth range through north;
  - ReflectorBase can then be published on PyPI, which does not accept a
    dependency on a git branch.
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
SNR files, orbits and station files under `data/refl_code/` (gnssrefl's
`REFL_CODE`), engine output under `data/runs/`, and any engines you add under
`engines/`. It is

- the folder named by `REFLECTORBASE_HOME`, if that is set;
- otherwise the checkout, when ReflectorBase runs from a git clone;
- otherwise `~/reflectorbase`.

`reflectorbase serve` prints it when it starts. Paths below are inside it.

## Starting a station

Every station on the map is ready to be streamed. You have to do two things
before one will start, and nothing else.

**1. Give ReflectorBase your caster login. Once, for all stations.**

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

**2. Give the station its `invsnr` input file. Once for each station.**

The `live-invsnr-demo` engine needs to know which azimuths look over water. Make
the file with gnssrefl, giving the station's position and limits, with
`REFL_CODE` pointing at the working folder's `data/refl_code`:

    export REFL_CODE=~/reflectorbase/data/refl_code
    invsnr_input spby -lat -42.546 -lon 147.931 -height 1.06 \
        -h1 1 -h2 8 -e1 5 -e2 25 -azim1 0 -azim2 80

[live-invsnr-demo](engines/live-invsnr-demo.md#the-invsnr-input-file) explains
each limit and how to choose them.

**Then start it.** Open the live page, choose the station and press
*start streaming*. If either of the two things is missing, the page says which.

## Stations

The map shows the GNSS-IR sites of [PSMSL](https://psmsl.org/data/gnssir/)
operated by Geoscience Australia that its caster is streaming. To bring the list
up to date, run:

    reflectorbase stations

To add a station on that caster by hand, copy an entry in
`reflectorbase/stations.json` and change its `code`, `name`, `igs`, `lat` and `lon`.
Stations on another caster are not supported yet.

Each station is compared with the nearest tide gauge of the IOC Sea Level
Station Monitoring Facility within 5 km, if there is one.
