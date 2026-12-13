#!/bin/sh
# Install a commit of this checkout on a server set up as deploy/README.md describes, then check its stations.
# usage: deploy/deploy.sh <ssh host> [commit]
# The commit defaults to the production branch, and must have passed CI on GitHub unless UNTESTED=1 is set.
set -eu
host=$1
commit=$(git rev-parse "${2:-production}")
root=/opt/reflectorbase

if [ "${UNTESTED:-}" != 1 ]; then
    runs=$(gh run list --workflow ci.yml --commit "$commit" --json conclusion --jq '.[].conclusion')
    if ! echo "$runs" | grep -qx success; then
        echo "CI has not passed for $commit; push it and wait, or set UNTESTED=1" >&2
        exit 1
    fi
fi

old=$(ssh "$host" "cat $root/app/COMMIT 2>/dev/null || true")
# Pages are read from disk at each request, so only a change outside them needs a restart.
restart=yes
if [ -n "$old" ] && git cat-file -e "$old" 2>/dev/null; then
    if ! git diff --name-only "$old" "$commit" | grep -qvE '^(reflectorbase/viewer/[^/]*\.(html|svg)|reflectorbase/engines/[^/]*/viewer/.*\.html|docs/|tests/|deploy/|README\.md|\.github/)'; then
        restart=no
    fi
fi

git archive "$commit" | ssh "$host" "rm -rf $root/app.new && mkdir -p $root/app.new && tar -x -C $root/app.new"
ssh "$host" "set -eu
    owner=\$(stat -c %U $root/home)
    echo $commit > $root/app.new/COMMIT
    rm -rf $root/app.old
    [ ! -d $root/app ] || mv $root/app $root/app.old
    mv $root/app.new $root/app
    chown -R \$owner: $root/app
    cd / && sudo -u \$owner $root/venv/bin/pip install -q $root/app
    [ $restart = no ] || systemctl restart reflectorbase
    echo installed $commit, restart: $restart"

# Stations take a few minutes to resume after a restart.
tries=0
until ssh "$host" "$root/venv/bin/python $root/app/deploy/check.py $root/home"; do
    tries=$((tries + 1))
    if [ $tries -ge 30 ]; then
        echo 'stations are still not healthy after ten minutes' >&2
        exit 1
    fi
    sleep 20
done
