# The engine folder

An engine is a folder under `engines/`:

    engines/<name>/
        engine.json     what the engine is and how to run it
        estimator/      required: reads SNR files and writes a run directory
        viewer/         optional: a default viewer with limited functionality is provided

## engine.json

```json
{
  "name": "live-invsnr-demo",
  "title": "live-invsnr-demo",
  "version": "0.1.0",
  "contract": 1,
  "bootstrap_days": 0,
  "live": ["{python}", "{engine}/estimator/engine.py", "live"],
  "replay": ["{python}", "{engine}/estimator/engine.py", "replay"]
}
```

| key | meaning |
| --- | --- |
| `name` | the folder's name |
| `title`, `version` | shown on the live page as `Engine: <title> <version>` |
| `contract` | the version of this contract the engine follows |
| `bootstrap_days` | days of archive the engine must replay before it can follow a station live; 0 if it can start from the SNR on disk |
| `live` | the start of the command that follows one station live |
| `replay` | the start of the command that replays days of one station |

In a command, `{python}` is the Python that runs ReflectorBase and `{engine}` is
the engine's folder. ReflectorBase adds the station and options after it; see
[The estimator](estimator.md#commands).

## Installing an engine

An engine is installed by putting its folder in `engines/`. An engine kept in a
repository of its own, with `engine.json` and `estimator/` at its top level, is
cloned straight in:

    git clone <the engine's repository> engines/<name>

The estimator runs in ReflectorBase's own Python environment, so install
whatever the engine needs into it, as the engine's own instructions say. Then
choose the engine as below.

## Choosing the engine

An instance runs one engine: the one named by the `REFLECTORBASE_ENGINE`
environment variable, or `live-invsnr-demo` if it is not set.
