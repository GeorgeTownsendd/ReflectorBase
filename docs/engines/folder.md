# The engine folder

An engine is a folder under `engines/` in the working folder (see
[Usage](../usage.md#the-working-folder)):

    engines/<name>/
        engine.json     what the engine is and how to run it
        estimator/      required: reads SNR rows and writes a run directory
        viewer/         the engine's own viewer; required unless the product is water level

## engine.json

```json
{
  "name": "gnssrefl-invsnr-rt",
  "title": "gnssrefl invsnr_rt",
  "version": "1.0.0",
  "contract": 2,
  "product": "water_level",
  "bootstrap_days": 7,
  "history_hours": 0,
  "run": ["{python}", "{engine}/estimator/engine.py"]
}
```

| key | meaning |
| --- | --- |
| `name` | the folder's name |
| `title`, `version` | shown on the live page as `Engine: <title> <version>` |
| `contract` | the version of this contract the engine follows |
| `product` | what the engine estimates: `water_level` or `soil_moisture`; `water_level` if it is not given |
| `bootstrap_days` | days of archive the engine must be fed before it can follow a station live, which the live page offers as the bootstrap length; 0 if it needs none |
| `history_hours` | hours of rows before its cursor that the engine wants fed again when it starts; 0 if it keeps all the state it needs |
| `batch` | optional; `true` if the engine publishes only once its rows have ended, with the whole period in hand, so its estimates are not causal |
| `run` | the start of the command that runs the engine on one station |

In the command, `{python}` is the Python that runs ReflectorBase and `{engine}`
is the engine's folder. ReflectorBase adds the station and options after it; see
[The estimator](estimator.md#the-command).

## Installing an engine

An engine is installed by putting its folder in `engines/`. An engine kept in a
repository of its own, with `engine.json` and `estimator/` at its top level, is
cloned straight in:

    git clone <the engine's repository> engines/<name>

The engine is not installed with pip. ReflectorBase runs it in its own Python
environment with the engine's `estimator/` folder first on `PYTHONPATH`, so a
package there, such as `estimator/<name>/`, imports as it is and `run` can name
it with `-m`. Only a library the engine needs that ReflectorBase does not
already have is installed into that environment. Then choose the engine as
below.

## Choosing the engine

An instance runs one engine: the one named by the `REFLECTORBASE_ENGINE`
environment variable, or `gnssrefl-invsnr-rt` if it is not set. The packaged engines,
`gnssrefl-invsnr-rt` and `soilmoisture-demo`, live inside the ReflectorBase
package under `reflectorbase/engines/`; a
folder of the same name under `engines/` is used instead when there is one.

## The product

The engine's `product` decides three things about the instance that runs it:

- the stations on the map, which are those of
  `reflectorbase/stations/<product>.json`;
- whether a station is compared with a tide gauge, which only a water level is;
- whether the engine needs a [viewer](viewer.md) of its own, which every
  product but water level does.

To show two products at once, run two instances on two ports, each with its own
engine.
