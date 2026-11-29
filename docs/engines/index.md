# What an engine is

```{note}
This describes version 1 of the engine contract, which is what ReflectorBase
and `live-invsnr-demo` do today. It is a draft and names may change before a
first stable release.
```

An engine turns SNR observations into estimates. A ReflectorBase instance runs
one engine, which can be the demo engine provided or one you supply yourself.
Every engine has the same two parts:

- an [estimator](estimator.md), which is required: a black box that takes SNR
  observations and produces estimates;
- a [viewer](viewer.md), which is optional. A default viewer with limited
  functionality is provided.

![SNR observations and optional additional inputs go into the estimator, a black box; a run directory of estimates comes out, and the viewer presents what is in it](../_static/engine.svg)

The estimator takes SNR observations, and any additional inputs it asks for,
and writes its estimates to a run directory. The viewer presents what is in the
run directory. A dashed outline marks what is optional.

Two engines exist today.

| engine | what it is |
| --- | --- |
| [live-invsnr-demo](live-invsnr-demo.md) | provided as a demo engine |
| ReflectorGraph | in development, not yet public |

`live-invsnr-demo` refits the last few hours of SNR at every publish and has no
viewer of its own. ReflectorGraph keeps its own state between publishes and adds
panels of its own beside the default viewer.
