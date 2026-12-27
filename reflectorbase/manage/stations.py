"""Build ``stations/water_level.json``, the list of stations a water level engine's map shows.

``reflectorbase stations`` reads the PSMSL GNSS-IR site table at
https://psmsl.org/data/gnssir/data/sites.json, takes the sites of one PSMSL
grouping, asks Geoscience Australia's NTRIP caster which mountpoints it
broadcasts and keeps the sites it is streaming.  A PSMSL four-character code is
not a key into any other network.  A station is bootstrappable when the caster
streams it, whatever PSMSL's flag says.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.request import Request

from . import open_url

HERE = Path(__file__).resolve().parent
SITES_URL = 'https://psmsl.org/data/gnssir/data/sites.json'
CASTER_URL = 'https://ntrip.data.gnss.ga.gov.au/'
SITE_URL = 'https://psmsl.org/data/gnssir/site.php?id={id}'
DEFAULT_OUT = HERE.parent / 'stations' / 'water_level.json'
SCHEMA_VERSION = 5
COUNTRY = 'AUS'

#: The reflector height a 30 s sample can still resolve, from
#: lambda / (4 dt d(sin e)/dt) at the fastest rise rate a 5-25 degree arc sees.
#: Past it the interferogram aliases and the site needs a high rate receiver.
SAMPLE_RATE_S = 30
MAX_RESOLVABLE_RH_M = 10.1

#: How close to that limit still warrants a warning.
MARGINAL_FRACTION = 0.8

#: PSMSL's flag values, which are its good and decommissioned map layers.
STATUS = {1: 'good', -1: 'decommissioned'}

#: The sourcetable's STR record, by position: the stream fields this file keeps.
STR_MOUNTPOINT, STR_IDENTIFIER, STR_FORMAT, STR_NAV = 1, 2, 3, 6

#: PSMSL states one reflector height per site page, in metres.
REFLECTOR_HEIGHT = re.compile(r'Reflector Height[^0-9-]*(-?\d+\.?\d*)')
TAGS = re.compile(r'<[^>]+>')


def read_sites(source: str) -> dict[str, dict[str, Any]]:
    """The PSMSL site table, from its URL or from a saved copy of it."""
    if '://' in source:
        with open_url(source, timeout=60) as stream:
            text = stream.read().decode('utf-8')
    else:
        text = Path(source).read_text(encoding='utf-8')
    sites = json.loads(text)
    if not isinstance(sites, dict):
        raise ValueError(f'{source} is not the site table: expected an object keyed by id')
    return sites


def read_sourcetable(source: str) -> dict[str, dict[str, str]]:
    """The caster's broadcasting streams by mountpoint, from its URL or a saved copy.

    An NTRIP caster answers a plain GET with its sourcetable, one STR record per
    stream it is broadcasting now.
    """
    if '://' in source:
        request = Request(source, headers={'Ntrip-Version': 'Ntrip/2.0',
                                           'User-Agent': 'NTRIP ReflectorBase'})
        with open_url(request, timeout=60) as stream:
            text = stream.read().decode('utf-8', 'replace')
    else:
        text = Path(source).read_text(encoding='utf-8')
    streams = {}
    for line in text.splitlines():
        if not line.startswith('STR;'):
            continue
        fields = line.split(';')
        if len(fields) <= STR_NAV:
            continue
        streams[fields[STR_MOUNTPOINT]] = {
            'identifier': fields[STR_IDENTIFIER],
            'format': fields[STR_FORMAT],
            'nav': fields[STR_NAV],
        }
    if not streams:
        raise ValueError(f'{source} carries no STR records: expected an NTRIP sourcetable')
    return streams


def read_reflector_height(source: str) -> float | None:
    """The one reflector height PSMSL states on a site page, in metres, or None.

    The page renders in HTML rather than JSON, so the figure is read from the
    stripped text.
    """
    if '://' in source:
        request = Request(source, headers={'User-Agent': 'ReflectorBase station list'})
        with open_url(request, timeout=60) as stream:
            text = stream.read().decode('utf-8', 'replace')
    else:
        text = Path(source).read_text(encoding='utf-8')
    found = REFLECTOR_HEIGHT.search(' '.join(TAGS.sub(' ', text).split()))
    return float(found.group(1)) if found else None


def read_heights(sites: list[dict[str, Any]], url_template: str) -> dict[str, float]:
    """Every site's reflector height, by PSMSL id, skipping the pages that omit it."""
    heights = {}
    for site in sites:
        height = read_reflector_height(url_template.format(id=site['ID']))
        if height is not None:
            heights[site['ID']] = height
    return heights


def describe_sampling(height: float | None) -> dict[str, Any] | None:
    """Whether a 30 s receiver can resolve this reflector height, or None without one.

    Past the limit the interferogram aliases, so the site has to be streamed and
    downloaded at a high rate instead.
    """
    if height is None:
        return None
    return {
        'rate_s': SAMPLE_RATE_S,
        'max_resolvable_rh_m': MAX_RESOLVABLE_RH_M,
        'high_rate_required': height >= MAX_RESOLVABLE_RH_M,
        'marginal': MARGINAL_FRACTION * MAX_RESOLVABLE_RH_M <= height < MAX_RESOLVABLE_RH_M,
    }


def mountpoint_for(igs: str) -> str:
    """The caster's mountpoint: the nine-character IGS name and a trailing zero."""
    return f'{igs.upper()}0'


def select_sites(sites: dict[str, dict[str, Any]], country_code: str) -> list[dict[str, Any]]:
    """The sites of one PSMSL country code, in code order, each carrying its id.

    The id is the table's key and the only way back to a site's own page, which
    is where PSMSL states the reflector height.
    """
    chosen = [dict(site, ID=key) for key, site in sites.items()
              if site.get('CountryCode') == country_code]
    return sorted(chosen, key=lambda site: site['Code'].lower())


def describe_stream(acronym: str, streams: dict[str, dict[str, str]] | None) -> dict[str, Any] | None:
    """What the caster broadcasts for one IGS acronym, or None without an acronym.

    ``mountpoint`` is recorded even when absent, so the page can say what was
    looked for rather than only that nothing was found.
    """
    if not acronym:
        return None
    mountpoint = mountpoint_for(acronym)
    stream = (streams or {}).get(mountpoint)
    record: dict[str, Any] = {'mountpoint': mountpoint, 'streaming': stream is not None}
    if stream is not None:
        record.update(identifier=stream['identifier'], format=stream['format'],
                      nav=stream['nav'],
                      constellations=[part for part in stream['nav'].split('+') if part])
    return record


def describe(site: dict[str, Any], streams: dict[str, dict[str, str]] | None = None,
             heights: dict[str, float] | None = None) -> dict[str, Any]:
    """One PSMSL site as the page reads it.

    ``country`` is the country of the IGS acronym, which is where the station
    stands; ``grouping`` is PSMSL's, which is by operator.  ``bootstrappable`` is
    the caster's answer alone: a station is worth bootstrapping exactly when a
    live stream can follow, whatever PSMSL last flagged.  It is None when no
    sourcetable was read, which is not the same as False.
    """
    others = [name.strip() for name in (site.get('alternativeProviders') or '').split(',') if name.strip()]
    acronym = site.get('IGSAcronym') or ''
    ntrip = describe_stream(acronym, streams)
    height = (heights or {}).get(site.get('ID'))
    return {
        'ntrip': ntrip,
        'bootstrappable': None if streams is None else bool(ntrip and ntrip['streaming']),
        'reflector_height_m': height,
        'sampling': describe_sampling(height),
        'code': site['Code'].lower(),
        # PSMSL's own number for the site, which is the only way to its page there
        'psmsl_id': site.get('ID'),
        'name': site['Name'],
        'igs': acronym or None,
        'country': acronym[-3:] if len(acronym) == 9 else None,
        'lat': float(site['Latitude']),
        'lon': float(site['Longitude']),
        'grouping': site.get('CountryCode'),
        'provider': site.get('provider') or None,
        'alternative_providers': others,
        'flag': site.get('flag'),
        'status': STATUS.get(site.get('flag'), 'unknown'),
    }


def build(sites: dict[str, dict[str, Any]], country_code: str = COUNTRY,
          sources: dict[str, Any] | None = None,
          streams: dict[str, dict[str, str]] | None = None,
          heights: dict[str, float] | None = None,
          streaming_only: bool = True) -> dict[str, Any]:
    """The whole station file: what was kept, and where it came from."""
    stations = [describe(site, streams, heights)
                for site in select_sites(sites, country_code)]
    grouped = len(stations)
    if streaming_only and streams is not None:
        stations = [station for station in stations if station['bootstrappable']]
    counts = {
        'psmsl_sites': len(sites),
        'grouping_sites': grouped,
        'stations': len(stations),
    }
    if streams is not None:
        counts['caster_streams'] = len(streams)
        counts['bootstrappable'] = sum(1 for station in stations if station['bootstrappable'])
    if heights is not None:
        counts['reflector_heights'] = len(heights)
        counts['high_rate_required'] = sum(
            1 for station in stations
            if station['sampling'] and station['sampling']['high_rate_required'])
    return {
        'schema_version': SCHEMA_VERSION,
        'generated_utc': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'sources': sources or {},
        'grouping': country_code,
        'counts': counts,
        'stations': stations,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='reflectorbase stations', description=__doc__)
    parser.add_argument('--sites', default=SITES_URL,
                        help='the PSMSL site table, its URL or a saved copy of it')
    parser.add_argument('--caster', default=CASTER_URL,
                        help='the NTRIP sourcetable, its URL or a saved copy of it; '
                             'empty to leave bootstrappability unknown')
    parser.add_argument('--sites-url', default=SITE_URL,
                        help='one PSMSL site page by id, which states the reflector '
                             'height; empty to leave the sampling verdict unknown')
    parser.add_argument('--country', default=COUNTRY, help='the PSMSL country code to keep')
    parser.add_argument('--all', action='store_true',
                        help='keep the sites the caster is not streaming too')
    parser.add_argument('--out', type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)

    sites = read_sites(args.sites)
    sources = {
        'psmsl': {'url': args.sites, 'sites': len(sites),
                  'note': 'the table page renders in JavaScript; this JSON is its source'},
    }
    streams = None
    if args.caster:
        streams = read_sourcetable(args.caster)
        sources['caster'] = {'url': args.caster, 'streams': len(streams),
                             'note': 'the mountpoints it broadcasts now, which is what '
                                     'a bootstrap can hand over to'}
    heights = None
    if args.sites_url:
        heights = read_heights(select_sites(sites, args.country), args.sites_url)
        sources['psmsl_sites'] = {'url': args.sites_url, 'heights': len(heights),
                                  'note': 'the reflector height each site page states, '
                                          'which decides whether 30 s can resolve it'}
    payload = build(sites, args.country, sources=sources, streams=streams, heights=heights,
                    streaming_only=not args.all)
    args.out.write_text(json.dumps(payload, indent=1, ensure_ascii=False, allow_nan=False) + '\n',
                        encoding='utf-8')
    counts = payload['counts']
    tail = ''
    if counts.get('bootstrappable') is not None:
        tail += f", {counts['bootstrappable']} bootstrappable"
    if counts.get('high_rate_required') is not None:
        tail += f", {counts['high_rate_required']} needing a high rate"
    print(f"{counts['stations']} of {counts['grouping_sites']} {args.country} sites kept{tail}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
