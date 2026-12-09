# The viewer

A viewer presents what the [estimator](estimator.md) wrote to the run directory.
ReflectorBase's own pages are the frame around it: the station map, and on the
live page the station list, the bootstrap, start and stop controls, the notes
about the stream and the clock. Below that frame is either the default viewer
or the engine's own.

## The default viewer

The default viewer presents water level, so a water level engine does not need
a viewer of its own. It shows:

- the nowcast and the lagged estimate beside the tide gauge, and their
  difference from it;
- the arcs, drawn as used or not used;
- the tracks in view, with each band green where it feeds the estimate or the
  engine would feed on it and red where it would not;
- where each track's reflection falls on the water;
- for any band, its latest pass as detrended SNR and its last ten arcs.

[What the default viewer reads](estimator.md#what-the-default-viewer-reads)
lists the files and fields. `gnssrefl-invsnr-rt` has no viewer of its own and uses
the default one.

## An engine's own viewer

An engine brings a viewer by having a `viewer/index.html` in its folder. An
engine whose product is not water level must have one, and the live page shows
it in place of the default viewer. A water level engine's own viewer is shown
below the default viewer, for what the default viewer does not present.

The page is loaded in a frame of its own as

    /engine/index.html?station=<station>&zone=<utc or local>

and is loaded again when another station is chosen. `zone` is the time zone the
live page is showing times in. When the user changes it, the page is not loaded
again but sent a message, `{"reflectorbase": {"zone": "utc"}}`, to redraw its
times by. It is given two more things.

**Its own files.** Everything in `viewer/` is served under `/engine/`: HTML,
JavaScript, CSS, JSON, SVG and PNG. ReflectorBase's copies of uPlot and Leaflet
are at `/vendor/`, should the viewer want them.

**The station's run directory, to read.** A file the estimator wrote is fetched
by its name:

    /api/live/<station>/run/<file name>

It is the live run's file when the live run has one, and otherwise the newest
bootstrap's, so a viewer can draw a bootstrap while it is still being replayed.
The answer is 404 until the file exists. The viewer decides what files its
estimator writes and how often it reads them; a whole-file JSON document that
the estimator replaces at each publish is the simplest to draw from.

A reference series the user has put at
`data/reference/<product>/<station>.csv` in the working folder is served as it
is at `/api/live/<station>/reference`, and is 404 when there is none.
ReflectorBase does not fetch or interpret it. Its first lines that start with
`#` name its source, which the live page shows among its attributions.

The viewer does not start or stop anything: the frame does. `soilmoisture-demo`
is an [example](soilmoisture-demo.md#the-viewer).
