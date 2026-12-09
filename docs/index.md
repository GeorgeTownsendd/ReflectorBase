# ReflectorBase

ReflectorBase manages NTRIP streams and engines for GNSS interferometric
reflectometry, behind a web viewer. It streams a station's SNR data from an
NTRIP caster, hands it to an engine that turns it into an estimate, and shows the
result. The packaged engines estimate water level, drawn beside the nearest tide
gauge, and soil moisture.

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
engines/gnssrefl-invsnr-rt
engines/soilmoisture-demo
```
