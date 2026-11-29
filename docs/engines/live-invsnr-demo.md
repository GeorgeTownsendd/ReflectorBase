# Example engine: live-invsnr-demo

`live-invsnr-demo` is provided as a demo engine. It turns the last few hours of
a station's SNR data into a water level and refits it every five minutes. It is
a simple example, small enough to read in one sitting, and it is not meant to be
the most accurate way to do this. More engines are in development, for example
ReflectorGraph.

## Where the method comes from

The engine is a small demonstration of inverse modelling of SNR data, introduced
by Strandberg, Hobiger and Haas (2016). It follows David Purnell's
implementation of that method, which [gnssrefl](https://github.com/kristinemlarson/gnssrefl)
(Kristine Larson's GNSS interferometric reflectometry package) distributes as
`invsnr`. It is not gnssrefl's code and leaves out much of what `invsnr` does.
For analysis, use gnssrefl itself.

- Strandberg, J., T. Hobiger and R. Haas (2016), Improving GNSS-R sea level
  determination through inverse modeling of SNR data, *Radio Science*, 51(8),
  1286-1296, doi:10.1002/2016RS006057.
- Purnell, D., N. Gomez, N. H. Chan, J. Strandberg, D. M. Holland and T. Hobiger
  (2020), Quantifying the uncertainty in ground-based GNSS-reflectometry sea
  level measurements, *IEEE Journal of Selected Topics in Applied Earth
  Observations and Remote Sensing*, 13, 4419-4428,
  doi:10.1109/JSTARS.2020.3010413.

## What it does

At each publish the engine:

1. takes the SNR rows of the last nine hours that lie inside the station's
   elevation and azimuth limits;
2. cuts them into arcs with gnssrefl's `extract_arcs`, one satellite on one
   signal rising or setting, each with its trend removed;
3. finds each arc's reflector height from its periodogram, and sets aside arcs
   whose peak is weak, whose height sits at a limit, or whose height is far from
   the curve through the others;
4. fits one cubic B-spline of reflector height against time to the detrended SNR
   of every remaining arc at once, each arc keeping its own amplitude and phase;
5. publishes the curve's value at that instant, which is the nowcast, and its
   value one hour earlier, which is the lagged estimate.

The engine keeps nothing between publishes but the recent rows. It needs no
bootstrap: when it starts, it asks ReflectorBase to feed it the last 33 hours
again, which is its nine-hour window and a day of history to draw.

## The invsnr input file

The engine takes its settings from the station's gnssrefl `invsnr` input file,
the JSON that `invsnr_input` writes, and will not start a station that has none.
It adds no format of its own, so the file that configures gnssrefl's `invsnr`
for a station configures this engine too.

Make it with gnssrefl:

    invsnr_input spby -lat -42.546 -lon 147.931 -height 1.06 \
        -h1 1 -h2 8 -e1 5 -e2 25 -azim1 0 -azim2 80

`invsnr_input` writes `$REFL_CODE/input/<station>/inv/<station>.inv.json`. The
engine looks there first, then in the two places `invsnr` itself looks:
`$REFL_CODE/input/<station>/<station>.inv.json` and
`$REFL_CODE/input/<station>.inv.json`.

The engine reads these keys and ignores the rest:

| key | meaning | `invsnr_input` option |
| --- | --- | --- |
| `rhlims` | lowest and highest reflector height, metres | `-h1`, `-h2` |
| `elvlims` | lowest and highest elevation angle, degrees | `-e1`, `-e2` |
| `azilims` | the azimuths that look over water, degrees | `-azim1`, `-azim2` |
| `pktnlim` | an arc's periodogram peak over its mean must reach this; 3.0 if not given | `-peak2noise` |
| `knot_space` | spacing of the spline's knots, hours; 3 if not given | `-knot_space` |

The azimuth limits matter most. An antenna on a pier or a shore sees land in
some directions, and arcs that reflect off land give heights metres away from
the water. With the default of 0 to 360 the result is not usable at most sites.

A range that runs through north, such as 240 up to 360 and on to 80, is given
with the larger azimuth first: `-azim1 240 -azim2 80`, which writes
`"azilims": [240, 80]`. gnssrefl's `invsnr` reads it the same way. The gnssrefl
that ReflectorBase installs accepts this; a released gnssrefl may still refuse
a first azimuth larger than the second, in which case edit `azilims` in the file
by hand.

## What it publishes

| | |
| --- | --- |
| publish interval | 5 minutes |
| window | the last 9 hours |
| nowcast | the fitted curve at the publish instant |
| lagged estimate | the fitted curve one hour before the publish instant |
| SNR sampling | one instant in every 30 seconds |

A track is the passes of one satellite, rising or setting, that begin at the
same azimuth, to within the 5 degrees gnssrefl's `tracks` matches arcs by. A
pass is placed on its track from its first row, so a pass still in progress has
one. A GPS track is passed about once a day and the tracks of the other
constellations every several days. The engine keeps the list in `paths.json`.

A track counts as active while one of its arcs is in the fit and the arc's
newest row is under ten minutes old. The engine learns
nothing about which tracks to trust: a track is inside the limits or it is not,
and an arc is used or set aside for one of the reasons in step 3.

The viewer colours each band of a track in view by what the engine says of
it: green where it feeds the estimate or is inside the limits and will feed once
its arc is long enough, and red where it is outside the limits.

## What to expect

On one day of live data at Spring Bay (`spby`), against the tide gauge, the
nowcast had an RMSE of about 10 cm and the lagged estimate about 5 cm, after
removing the median difference. The nowcast is the weak part: the end of a
spline is supported by the fewest arcs, so it moves as later data arrives.

Known limits:

- no correction for atmospheric refraction;
- GPS L2 is treated as one signal, with no separate handling of L2C;
- one azimuth range per station, as the invsnr input file has;
- a replay runs at about four CPU-minutes per day of data.
