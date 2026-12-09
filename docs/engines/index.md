# What an engine is

```{note}
This describes version 3 of the engine contract. It is a draft and names may
change before a first stable release.
```

An engine turns SNR observations into estimates of one product: water level or
soil moisture today. A ReflectorBase instance runs one engine, which can be a
demo engine provided or one you supply yourself, and the engine's product
decides which stations the instance shows. Every engine has the same two parts:

- an [estimator](estimator.md), which is required: a black box that takes SNR
  observations and produces estimates;
- a [viewer](viewer.md), which a water level engine may leave out, because the
  default viewer presents water level. An engine of any other product brings
  its own.

![SNR observations and optional additional inputs go into the estimator, a black box; a run directory of estimates comes out, and the viewer presents what is in it](../_static/engine.svg)

The estimator takes SNR observations, and any additional inputs it asks for,
and writes its estimates to a run directory. The viewer presents what is in the
run directory. A dashed outline marks what is optional.

Five engines exist today.

| engine | product | what it is |
| --- | --- | --- |
| [gnssrefl-invsnr-rt](gnssrefl-invsnr-rt.md) | water level | thin adapter for `gnssrefl.invsnr_rt` in `reflectorbase/engines/` |
| [soilmoisture-demo](soilmoisture-demo.md) | soil moisture | demo engine in `reflectorbase/engines/` |
| gnssrefl-subdaily | water level | batch passthrough to gnssrefl's `auto_mask`, `gnssir` and `subdaily` in `reflectorbase/engines/` |
| gnssrefl-vwc | soil moisture | batch passthrough to gnssrefl's `gnssir`, `phase` and `vwc` in `reflectorbase/engines/` |
| ReflectorGraph | water level | in development, not yet public |

`gnssrefl-invsnr-rt` wraps `gnssrefl.invsnr_rt` as a ReflectorBase engine and uses the
default viewer. `soilmoisture-demo` keeps a year of arcs and brings the
viewer that draws them. ReflectorGraph keeps its own state between publishes and
adds panels of its own below the default viewer. The two batch passthroughs
write the rows they are fed back out as SNR day files and run gnssrefl's own
commands over them once the rows end, so they suit a replayed archive and not a
live stream.
