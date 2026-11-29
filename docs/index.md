# ReflectorBase

ReflectorBase manages NTRIP streams and engines for GNSS interferometric
reflectometry, behind a web viewer. It streams a station's SNR data from an
NTRIP caster, hands it to an engine that turns it into a water level, and draws
the result beside the nearest tide gauge.

```{toctree}
:caption: ReflectorBase
:maxdepth: 1

architecture
usage
```

```{toctree}
:caption: Engines
:maxdepth: 1

engines/index
engines/folder
engines/estimator
engines/viewer
engines/live-invsnr-demo
```
