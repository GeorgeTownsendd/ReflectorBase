# Running ReflectorBase on a server

These files run ReflectorBase as a service on a Linux server and install new
commits on it.

## Layout on the server

| path | what |
| --- | --- |
| `/opt/reflectorbase/app` | the installed commit, named in `app/COMMIT` |
| `/opt/reflectorbase/venv` | the Python environment |
| `/opt/reflectorbase/home` | the working folder: `data/` and `engines/` |

## Setting up

1. Make a user for the service and the three folders, owned by it.
2. Make the environment: `python3 -m venv /opt/reflectorbase/venv`.
3. Put the caster login in `home/data/refl_code/input/stream2snr.json`, as the
   usage page describes.
4. Copy the unit files here into `/etc/systemd/system/`. To run another engine,
   put it under `home/engines/` and name it in a drop-in,
   `/etc/systemd/system/reflectorbase.service.d/local.conf`:

       [Service]
       Environment=REFLECTORBASE_ENGINE=<engine>

5. Enable `reflectorbase.service`, `reflectorbase-keep-live.timer` and
   `reflectorbase-check.timer`.

The server listens on `127.0.0.1:8001`. Put a web server in front of it for
TLS and logins.

## Installing a commit

From a checkout, with ssh access to the server as root:

    deploy/deploy.sh <ssh host> [commit]

The commit defaults to the `production` branch, which holds only what the
server runs. The script refuses a commit that has not passed CI on GitHub
(it asks with `gh`); set `UNTESTED=1` to install one anyway. To release, merge
`master` into `production`, push it, wait for CI, and run the script.

It copies the commit, installs it, restarts the service unless only pages
changed, and waits until every station on the live list is healthy.

## Watching it

`reflectorbase-keep-live.timer` restarts stations that have stopped.
`reflectorbase-check.timer` runs `check.py` every ten minutes; the unit fails
while a station is neither running nor bootstrapping, or reports a fault, which
`systemctl --failed` and the journal show.
