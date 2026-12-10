#!/usr/bin/env python3
"""
Teilt einen OSM-Auszug (z. B. Baden-Württemberg von Geofabrik) in eine Datei pro Gemeinde auf.

Eingabe: eine .osm.pbf-Datei, am besten vorher mit osmium-tool gefiltert:
  osmium tags-filter bw.osm.pbf w/highway r/boundary=administrative,postal_code n/place -o gefiltert.osm.pbf

Ausgabe (im Zielordner, z. B. daten/):
  <prefix>/<gemeinde-id>.json   Straßen (Name, Typ, PLZ, Verlauf) und Teilorte einer Gemeinde
  index.json                    Suchindex: Stand, Gemeinden mit Landkreis, Datei, PLZ, Teilort-Namen

Aufruf:
  python3 build_region.py gefiltert.osm.pbf daten --prefix bw --land "Baden-Württemberg"
"""
import argparse, datetime, json, os, shutil, sys
from collections import defaultdict

import osmium
import shapely
from shapely import wkb
from shapely.geometry import Point, LineString
from shapely.strtree import STRtree

HIGHWAYS = set(('primary secondary tertiary unclassified residential living_street pedestrian service road '
                'primary_link secondary_link tertiary_link track path footway cycleway bridleway steps').split())
PLACES = {'city', 'town', 'village', 'suburb', 'quarter', 'hamlet', 'neighbourhood'}
ROUND = 5   # Nachkommastellen der Koordinaten (5 ≈ 1 m)

wkbfab = osmium.geom.WKBFactory()


def log(*a):
    print(*a, file=sys.stderr, flush=True)


class AreaHandler(osmium.SimpleHandler):
    """1. Durchgang: Landesgrenze, Kreise, Gemeinden, PLZ-Gebiete und Orte (place=*)."""

    def __init__(self, land):
        super().__init__()
        self.land_name = land
        self.land, self.kreise, self.gemeinden, self.plz, self.places = [], [], [], [], []

    def area(self, a):
        t = a.tags
        b = t.get('boundary')
        if b not in ('administrative', 'postal_code'):
            return
        try:
            geom = wkb.loads(wkbfab.create_multipolygon(a), hex=True)
        except Exception:
            return
        if not geom.is_valid:
            geom = shapely.make_valid(geom)
        if b == 'postal_code':
            pc = t.get('postal_code')
            if pc and len(pc) == 5 and pc.isdigit():
                self.plz.append((pc, geom))
            return
        lvl, name = t.get('admin_level'), t.get('name')
        if not name:
            return
        if lvl == '4' and name == self.land_name:
            self.land.append(geom)
        elif lvl == '6':
            self.kreise.append((t.get('name:de') or name, geom,
                                t.get('de:amtlicher_gemeindeschluessel') or t.get('de:regionalschluessel') or ('r%d' % a.orig_id())))
        elif lvl == '8':
            gid = (t.get('de:amtlicher_gemeindeschluessel') or t.get('de:regionalschluessel')
                   or ('r%d' % a.orig_id()))
            self.gemeinden.append({'id': gid, 'name': t.get('name:de') or name, 'geom': geom})

    def node(self, n):
        t = n.tags
        if t.get('place') in PLACES and t.get('name') and n.location.valid():
            self.places.append({'id': n.id, 'n': t.get('name:de') or t.get('name'), 't': t.get('place'),
                                'lat': round(n.location.lat, ROUND), 'lon': round(n.location.lon, ROUND)})


class WayHandler(osmium.SimpleHandler):
    """2. Durchgang: Straßen mit Namen der passenden Gemeinde und PLZ zuordnen."""

    def __init__(self, find_gem, find_plz):
        super().__init__()
        self.find_gem, self.find_plz = find_gem, find_plz
        self.out = defaultdict(list)    # Gemeinde-Index -> Liste fertig serialisierter Straßen
        self.n = 0

    def way(self, w):
        t = w.tags
        h, name = t.get('highway'), t.get('name')
        if h not in HIGHWAYS or not name:
            return
        try:
            pts = [(n.location.lat, n.location.lon) for n in w.nodes]
        except osmium.InvalidLocationError:
            return
        if len(pts) < 2:
            return
        mid = LineString([(lon, lat) for lat, lon in pts]).interpolate(0.5, normalized=True)
        g = self.find_gem(mid)
        if g is None:
            return
        rec = {'n': name, 'h': h, 'g': [[round(a, ROUND), round(b, ROUND)] for a, b in pts]}
        p = self.find_plz(mid)
        if p:
            rec['p'] = p
        self.out[g].append(json.dumps(rec, ensure_ascii=False, separators=(',', ':')))
        self.n += 1
        if self.n % 200000 == 0:
            log(f'  {self.n} Straßenabschnitte …')


def lookup(items, geoms):
    tree = STRtree(geoms)

    def find(pt):
        for i in tree.query(pt, predicate='intersects'):
            return items[i]
        return None
    return find


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('pbf')
    ap.add_argument('outdir')
    ap.add_argument('--prefix', default='bw')
    ap.add_argument('--land', default='Baden-Württemberg')
    args = ap.parse_args()

    log('1/3 Grenzen und Orte lesen …')
    ah = AreaHandler(args.land)
    ah.apply_file(args.pbf, locations=True, idx='flex_mem')
    if not ah.land:
        sys.exit(f'Landesgrenze "{args.land}" nicht gefunden.')
    land = shapely.unary_union(ah.land)
    shapely.prepare(land)
    gem = [g for g in ah.gemeinden if land.contains(g['geom'].representative_point())]
    # doppelte IDs vermeiden
    seen = set()
    for g in gem:
        if g['id'] in seen:
            g['id'] = g['id'] + '-' + str(len(seen))
        seen.add(g['id'])
    find_kreis = lookup([k for k, _, _ in ah.kreise], [g for _, g, _ in ah.kreise]) if ah.kreise else (lambda p: None)
    for g in gem:
        g['kreis'] = find_kreis(g['geom'].representative_point()) or ''
    # Stadtkreise (z. B. Stuttgart): nur als Kreis eingetragen, ohne eigene Gemeindegrenze
    in_gem = lookup(list(range(len(gem))), [g['geom'] for g in gem]) if gem else (lambda p: None)
    for name, geom, kid in ah.kreise:
        pt = geom.representative_point()
        if land.contains(pt) and in_gem(pt) is None:
            gem.append({'id': kid, 'name': name, 'geom': geom, 'kreis': name})
            log(f'  Stadtkreis als Gemeinde: {name}')
    log(f'  {len(gem)} Gemeinden, {len(ah.kreise)} Kreise, {len(ah.plz)} PLZ-Gebiete, {len(ah.places)} Orte')
    find_gem = lookup(list(range(len(gem))), [g['geom'] for g in gem])
    find_plz = lookup([p for p, _ in ah.plz], [g for _, g in ah.plz]) if ah.plz else (lambda p: None)

    log('2/3 Straßen zuordnen …')
    wh = WayHandler(find_gem, find_plz)
    wh.apply_file(args.pbf, locations=True, idx='flex_mem')
    log(f'  {wh.n} Straßenabschnitte mit Namen')

    places_by_gem = defaultdict(list)
    for pl in ah.places:
        pt = Point(pl['lon'], pl['lat'])
        g = find_gem(pt)
        if g is None:
            continue
        p = find_plz(pt)
        if p:
            pl = dict(pl, p=p)
        places_by_gem[g].append(pl)

    log('3/3 Dateien schreiben …')
    outdir = os.path.join(args.outdir, args.prefix)
    if os.path.isdir(outdir):
        shutil.rmtree(outdir)
    os.makedirs(outdir)
    today = datetime.date.today().isoformat()
    index, total = [], 0
    for i, g in sorted(enumerate(gem), key=lambda x: x[1]['name']):
        streets = wh.out.get(i)
        if not streets:
            continue
        places = places_by_gem.get(i, [])
        rel = f'{args.prefix}/{g["id"]}.json'
        head = json.dumps({'name': g['name'], 'kreis': g['kreis'],
                           'source': '© OpenStreetMap-Mitwirkende, ODbL'}, ensure_ascii=False, separators=(',', ':'))
        body = (head[:-1] + ',"places":' + json.dumps(places, ensure_ascii=False, separators=(',', ':'))
                + ',"streets":[' + ','.join(streets) + ']}')
        with open(os.path.join(args.outdir, rel), 'w', encoding='utf-8') as f:
            f.write(body)
        total += len(body.encode())
        plz = sorted({json.loads(s).get('p') for s in streets} - {None})
        aliases = sorted({p['n'] for p in places if p['t'] != 'city'} - {g['name']})
        index.append({'name': g['name'], 'kreis': g['kreis'], 'file': rel, 'plz': plz, 'aliases': aliases})

    with open(os.path.join(args.outdir, 'index.json'), 'w', encoding='utf-8') as f:
        json.dump({'updated': today, 'region': args.land, 'gemeinden': index}, f,
                  ensure_ascii=False, separators=(',', ':'))
    log(f'Fertig: {len(index)} Gemeinden, {total / 1e6:.1f} MB')


if __name__ == '__main__':
    main()
