# Example engine: soilmoisture-demo

`soilmoisture-demo` is provided as a demo engine. It gives a soil moisture value
for every GPS L2C arc as the arc ends, and a curve through them. It is the
example of an engine whose product is not water level: it writes its own files
and brings the viewer that draws them. It is a proof of concept, small enough to
read in one sitting, and is not validated.

## Where the method comes from

The engine is a small streaming copy of the soil moisture commands of
[gnssrefl](https://github.com/kristinemlarson/gnssrefl), `vwc_input`, `phase`
and `vwc`, which implement the method of Chew, Small, Larson and Zavorotny. It
is not gnssrefl's code and leaves out much of what those commands do. For
analysis, use gnssrefl itself.

- Chew, C. C., E. E. Small, K. M. Larson and V. U. Zavorotny (2014), Effects of
  near-surface soil moisture on GPS SNR data: development of a retrieval
  algorithm for soil moisture, *IEEE Transactions on Geoscience and Remote
  Sensing*, 52(1), 537-543, doi:10.1109/TGRS.2013.2242332.

## What it does

1. It keeps the rows of GPS satellites on L2C between 5 and 25 degrees of
   elevation, one for each satellite every 30 seconds.
2. A satellite that has been silent for ten minutes has ended its arc. The arc
   must reach within 2 degrees of both elevation limits. Its SNR is taken to
   volts, a fourth-order polynomial in elevation is removed, and its reflector
   height is the peak of its periodogram, which must stand 3 times over the
   mean.
3. The arc is placed on a track: the passes of that satellite, rising or
   setting, whose lowest point is within 5 degrees of azimuth of each other.
4. When a track has 30 arcs, the median of their heights becomes its fixed
   height. Every arc of the track, those 30 and each one after, gives the phase
   of a sine at that fixed height.
5. A track's phases are turned over, because the phase falls as the soil wets,
   and zeroed on the median of their driest fifth. Phases from 20 degrees below
   that level to 60 above it are kept and become volumetric water content at
   1.48 percent per degree.
6. A smoothing spline through every arc's value is the curve. A track whose
   values scatter more than 10 percent about it is left out and the curve is
   drawn again. The whole series is then moved so that the curve's driest is 5
   percent, the soil at its driest.

Steps 5 and 6 are done again over every arc held at each publish, so earlier
values move as a track's driest fifth is learned.

## What it needs

| | |
| --- | --- |
| bootstrap | 365 days, so that each track's driest fifth comes from a whole year |
| publish interval | one hour of stream time, when an arc has ended in it, and the end of each UTC day |
| estimate of now | the curve at the last arc, drawn through the arcs of the last 21 days |
| stations | those of `reflectorbase/stations/soil_moisture.json` |

A year at Mitchell (`mchl`) is about 22,000 arcs on 66 tracks, each track at a
height near 1.7 m, and replays in about eight minutes.

## What it writes

| file | what |
| --- | --- |
| `soil_moisture.json` | the whole series as it now stands, replaced at each publish: every arc's time, value and track, the curve each hour, the estimate of now and the tracks |
| `soil_moisture_estimates.jsonl` | one `soil_moisture_estimate` record at each publish: the estimate of now as it was published |
| `soil_arcs.jsonl` | one `soil_arc` record for each arc as it ends: its height, phase and value, or why it was not used |
| `paths.json` | the tracks |
| `run_metadata.json`, `checkpoint.json.gz`, `checkpoints/` | as [every engine](estimator.md#what-it-writes) writes them |

A day's file in `checkpoints/` holds only the cursor; the state is in
`checkpoint.json.gz`.

## The viewer

`viewer/index.html` reads `soil_moisture.json` every 30 seconds through
`/api/live/<station>/run/soil_moisture.json` and draws the arcs, the curve and
the table of tracks. It needs no other route.

If there is a reference series at `data/reference/soil_moisture/<station>.csv`
in the working folder, the viewer draws it too. The file is yours to make;
ReflectorBase does not download it. Lines that start with `#` name its source,
which the live page shows among its attributions. The rest is CSV with these
columns:

| column | meaning |
| --- | --- |
| `timestamp` | ISO 8601, UTC |
| `precipitation_mm` | rain in the interval, which the viewer adds up over each UTC day |
| `soil_moisture_m3m3` | a reference soil moisture, as a fraction by volume |

## Known limits

- GPS L2C alone, as gnssrefl's soil moisture method is validated for.
- No correction for vegetation, which gnssrefl's `vwc` makes from the
  amplitudes.
- No levelling by season: one dry level for each track over everything held.
- No correction for atmospheric refraction, which shifts a track's phase by a
  near constant that its own dry level takes out.
- Snow is not looked for.
- A track's height is fixed from its first 30 arcs and never changed.
- One arc scatters by about 7 percent of volume about the curve, so the curve
  is the product and the arcs are its evidence.
- The estimate of now is the end of a spline, supported by the fewest arcs, and
  moves as later arcs arrive.
