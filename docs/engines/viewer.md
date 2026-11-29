# The viewer

A viewer is the optional part of an [engine](index.md). It presents what the
[estimator](estimator.md) wrote to the run directory.

## The default viewer

An engine does not need a viewer of its own. ReflectorBase provides a default
viewer with limited functionality, which presents what every estimator writes:

- the station map;
- the nowcast and the lagged estimate beside the tide gauge, and their
  difference from it;
- the arcs, drawn as used or not used;
- the tracks in view, with each band green where it feeds the estimate or the
  engine would feed on it and red where it would not;
- where each track's reflection falls on the water;
- for any band, its latest pass as detrended SNR and its last ten arcs.

[What it writes](estimator.md#what-it-writes) lists the files and fields the
default viewer reads. `live-invsnr-demo` has no viewer of its own and uses the
default one.

## An engine's own viewer

An engine can bring a viewer of its own, in its `viewer/` folder, to present
what the default viewer does not. How an engine's viewer is added to
ReflectorBase is not yet defined.
