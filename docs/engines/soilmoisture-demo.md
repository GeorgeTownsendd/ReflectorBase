# Example engine: soilmoisture-demo

`soilmoisture-demo` is provided as a demo engine. It is the example of an engine
whose product is not water level: it writes its own files and brings the viewer
that draws them. It is a proof of concept and has not been validated against
anything.

## The method

The method is gnssrefl's, described in its
[soil moisture documentation](https://gnssrefl.readthedocs.io/en/latest/pages/README_vwc.html).
The retrieval was developed in:

- Chew, C. C., E. E. Small, K. M. Larson and V. U. Zavorotny (2014), Effects of
  near-surface soil moisture on GPS SNR data: development of a retrieval
  algorithm for soil moisture, *IEEE Transactions on Geoscience and Remote
  Sensing*, 52(1), 537-543, doi:10.1109/TGRS.2013.2242332.

The engine is not gnssrefl's code. For analysis, use gnssrefl itself.

## What the engine adds

gnssrefl works a station's soil moisture out from finished days, with its
`vwc_input`, `phase` and `vwc` commands. This engine does those steps on a
stream:

- an arc gets its soil moisture value when it ends, not when its day is
  processed;
- a track's fixed height is set once the track has 30 arcs, so tracks are
  chosen as the data arrives;
- each track's dry level and the curve through the arcs are worked out again
  over every arc held at each publish, so earlier values move as more is
  learned;
- the result is a curve through the arcs and an estimate of now.

## What it leaves out

- every signal but GPS L2C;
- gnssrefl's vegetation correction;
- gnssrefl's levelling by season: there is one dry level for each track, and
  the whole series is moved so that the curve's driest is 5 percent;
- atmospheric refraction;
- any check for snow.

## What it needs

| | |
| --- | --- |
| bootstrap | 365 days, so that each track's dry level comes from a whole year |
| publish interval | one hour of stream time, when an arc has ended in it, and the end of each UTC day |
| stations | those of `reflectorbase/stations/soil_moisture.json` |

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
the table of tracks.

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
