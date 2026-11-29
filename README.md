# ReflectorBase

ReflectorBase manages NTRIP streams and engines for GNSS interferometric
reflectometry, behind a web viewer. It streams a station's SNR data from an
NTRIP caster, hands it to an engine that turns it into a water level, and draws
the result beside the nearest tide gauge.

It is built on [gnssrefl](https://github.com/kristinemlarson/gnssrefl).

**ReflectorBase is under active development. Expect things to change.**

## Documentation

See <https://reflectorbase.readthedocs.io>: the architecture, usage, and what an engine is.

## Licence

GPL-3.0. See [LICENSE](LICENSE).
