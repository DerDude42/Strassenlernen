#!/usr/bin/env python3
"""
Teilt einen OSM-Auszug (z. B. Baden-Württemberg von Geofabrik) in eine Datei pro Gemeinde auf
und ordnet jede Straße ihrem Teilort zu.

Eingabe: eine .osm.pbf-Datei, am besten vorher mit osmium-tool gefiltert:
  osmium tags-filter bw.osm.pbf w/highway r/boundary=administrative,postal_code nwr/place \
      nwr/addr:street nwr/landuse=residential,commercial,industrial,retail,farmyard -o gefiltert.osm.pbf

Ausgabe (im Zielordner, z. B. daten/):
  <prefix>/<gemeinde-id>.json   Straßen (Name, Typ, PLZ, Teilort, Verlauf) und Orte einer Gemeinde
  index.json                    Suchindex: Stand, Gemeinden mit Landkreis, Datei, PLZ, Teilort-Namen

Teilort einer Straße, in dieser Rangfolge:
  1. grenze   – Ortsteil-/Stadtteilgrenze (admin_level 9/10) oder als Fläche gezeichneter Ort (place=*);
                liegen in der Grenze mehrere Dörfer/Weiler (Ortschaft aus mehreren Dörfern), wird
                innerhalb davon nach Siedlung bzw. nächstem Dorf aufgeteilt
  2. adresse  – Hausnummern mit Teilort-Angabe (addr:suburb/hamlet/district/place) an derselben Straße in der Nähe
  3. siedlung – zusammenhängende bebaute Fläche (landuse) mit genau einem Ort darin
                bzw. nächster Ort innerhalb dieser Siedlung
  4. mitte    – nächstgelegener Ortsmittelpunkt

Aufruf:
  python3 build_region.py gefiltert.osm.pbf daten --prefix bw --land "Baden-Württemberg"
"""
import argparse, datetime, json, math, os, shutil, sys
from collections import Counter, defaultdict

import osmium
import shapely
from shapely import wkb
from shapely.geometry import Point, LineString
from shapely.strtree import STRtree

HIGHWAYS = set(('primary secondary tertiary unclassified residential living_street pedestrian service road '
                'primary_link secondary_link tertiary_link track path footway cycleway bridleway steps').split())
PLACES = {'city', 'town', 'village', 'suburb', 'quarter', 'hamlet', 'neighbourhood'}
TEIL_PLACES = PLACES - {'city', 'town'}
DORF = {'village', 'hamlet'}                       # eigenständige Dörfer und Weiler
PATHS = {'track', 'path', 'footway', 'cycleway', 'bridleway', 'steps'}
MIN_TEIL = 3         # Teilorte mit weniger Straßennamen gelten als Einzelhof          # als Fläche gezeichnete Orte, die Teilorte sind
LANDUSE = {'residential', 'commercial', 'industrial', 'retail', 'farmyard'}
ADDR_KEYS = ('addr:suburb', 'addr:hamlet', 'addr:district', 'addr:place')
ROUND = 5            # Nachkommastellen der Koordinaten (5 ≈ 1 m)
M = 1 / 111_000      # 1 Meter in Grad (Breite)
ADDR_RADIUS = 120 * M
SETTLE_BUFFER = 40 * M

wkbfab = osmium.geom.WKBFactory()


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def to_geom(a):
    g = wkb.loads(wkbfab.create_multipolygon(a), hex=True)
    return g if g.is_valid else shapely.make_valid(g)


class AreaHandler(osmium.SimpleHandler):
    """1. Durchgang: Grenzen, Orte, Teilort-Flächen, Adressen mit Teilort, bebaute Flächen."""

    def __init__(self, land):
        super().__init__()
        self.land_name = land
        self.land, self.kreise, self.gemeinden, self.plz, self.places = [], [], [], [], []
        self.teilflaechen = []   # (name, geom)  Ortsteilgrenzen / place-Flächen
        self.addr = []           # (lon, lat, straße, teilort)
        self.landuse = []        # geom

    def area(self, a):
        t = a.tags
        b, lu, pl = t.get('boundary'), t.get('landuse'), t.get('place')
        sub = next((t.get(k) for k in ADDR_KEYS if t.get(k)), None)
        if not (b in ('administrative', 'postal_code') or lu in LANDUSE or pl in TEIL_PLACES
                or (sub and t.get('addr:street'))):
            return
        try:
            geom = to_geom(a)
        except Exception:
            return
        if sub and t.get('addr:street'):
            c = geom.representative_point()
            self.addr.append((c.x, c.y, t.get('addr:street'), sub))
        if lu in LANDUSE:
            self.landuse.append(geom)
        name = t.get('name:de') or t.get('name')
        if pl in TEIL_PLACES and name:
            self.teilflaechen.append((name, geom))
        if b == 'postal_code':
            pc = t.get('postal_code')
            if pc and len(pc) == 5 and pc.isdigit():
                self.plz.append((pc, geom))
            return
        if b != 'administrative' or not name:
            return
        lvl = t.get('admin_level')
        if lvl == '4' and t.get('name') == self.land_name:
            self.land.append(geom)
        elif lvl == '6':
            self.kreise.append((name, geom, t.get('de:amtlicher_gemeindeschluessel')
                                or t.get('de:regionalschluessel') or ('r%d' % a.orig_id())))
        elif lvl == '8':
            gid = (t.get('de:amtlicher_gemeindeschluessel') or t.get('de:regionalschluessel')
                   or ('r%d' % a.orig_id()))
            self.gemeinden.append({'id': gid, 'name': name, 'geom': geom})
        elif lvl in ('9', '10'):
            self.teilflaechen.append((name, geom))

    def node(self, n):
        t = n.tags
        if not n.location.valid():
            return
        if t.get('place') in PLACES and t.get('name'):
            self.places.append({'id': n.id, 'n': t.get('name:de') or t.get('name'), 't': t.get('place'),
                                'lat': round(n.location.lat, ROUND), 'lon': round(n.location.lon, ROUND)})
        sub = next((t.get(k) for k in ADDR_KEYS if t.get(k)), None)
        if sub and t.get('addr:street'):
            self.addr.append((n.location.lon, n.location.lat, t.get('addr:street'), sub))


class WayHandler(osmium.SimpleHandler):
    """2. Durchgang: Straßen mit Namen der passenden Gemeinde und PLZ zuordnen."""

    def __init__(self, find_gem, find_plz):
        super().__init__()
        self.find_gem, self.find_plz = find_gem, find_plz
        self.ways = defaultdict(list)   # Gemeinde-Index -> Liste von Straßen-Datensätzen
        self.n = 0

    def way(self, w):
        t = w.tags
        h, name = t.get('highway'), t.get('name')
        if h not in HIGHWAYS or not name:
            return
        try:
            pts = [(n.location.lon, n.location.lat) for n in w.nodes]
        except osmium.InvalidLocationError:
            return
        if len(pts) < 2:
            return
        line = LineString(pts)
        mid = line.interpolate(0.5, normalized=True)
        g = self.find_gem(mid)
        if g is None:
            return
        rec = {'n': name, 'h': h, 'g': [[round(b, ROUND), round(a, ROUND)] for a, b in pts],
               'line': line, 'mid': mid}
        p = self.find_plz(mid)
        if p:
            rec['p'] = p
        self.ways[g].append(rec)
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


def nearest_place(pt, places):
    best, bd = None, math.inf
    k = math.cos(math.radians(pt.y))
    for p in places:
        d = (p['lat'] - pt.y) ** 2 + ((p['lon'] - pt.x) * k) ** 2
        if d < bd:
            best, bd = p, d
    return best


def assign_teilorte(gem, ways, places, teilflaechen, addr, landuse, stats):
    """Setzt rec['t'] (Teilort) für jede Straße einer Gemeinde."""
    gname = gem['name']
    ggeom = gem['geom']
    # Orte der Gemeinde; Gemeinde-Hauptort zählt auch als Teilort
    pl = [p for p in places if p['t'] in PLACES]
    if not pl:
        for r in ways:
            r['t'] = gname
        stats['ohne Orte'] += len(ways)
        return

    # 1. Ortsteilgrenzen / place-Flächen (nur die, die überwiegend in der Gemeinde liegen)
    flaechen = [(n, g) for n, g in teilflaechen
                if n != gname and ggeom.intersection(g).area > 0.5 * g.area]
    find_flaeche = None
    if flaechen:
        ftree = STRtree([g for _, g in flaechen])
        fareas = [g.area for _, g in flaechen]

        # Dörfer/Weiler je Fläche: eine Ortschaft (z. B. Kirchen bei Ehingen) umfasst oft mehrere
        fdoerfer = [[p for p in pl if p['t'] in DORF and g.contains(Point(p['lon'], p['lat']))]
                    for _, g in flaechen]

        def find_flaeche(pt):
            # bei verschachtelten Grenzen (z. B. Kernstadt > Stadtteil) die kleinste, also feinste nehmen
            hits = ftree.query(pt, predicate='intersects')
            if not len(hits):
                return None, []
            i = min(hits, key=lambda i: fareas[i])
            return flaechen[i][0], fdoerfer[i]

    # 2. Adressen: Punkte mit Straßennamen und Teilort
    if addr:
        atree = STRtree([Point(x, y) for x, y, _, _ in addr])

    # 3. Siedlungen: bebaute Flächen zusammenfassen, Orte darin zuordnen
    siedl, siedl_places = [], []
    if landuse:
        merged = shapely.unary_union([g.buffer(SETTLE_BUFFER) for g in landuse])
        parts = list(merged.geoms) if hasattr(merged, 'geoms') else [merged]
        for part in parts:
            inside = [p for p in pl if part.contains(Point(p['lon'], p['lat']))]
            if inside:
                siedl.append(part)
                siedl_places.append(inside)
    stree = STRtree(siedl) if siedl else None

    def find_siedlung(pt):
        if stree is None:
            return None
        hit = stree.query(pt, predicate='intersects')
        if len(hit):
            return siedl_places[hit[0]]
        # außerhalb: nächste Siedlung, wenn nicht weiter als 300 m entfernt
        i = stree.nearest(pt)
        return siedl_places[i] if siedl[i].distance(pt) < 300 * M else None

    for r in ways:
        mid = r['mid']
        # 1.
        if find_flaeche:
            n, doerfer = find_flaeche(mid)
            if n:
                if len(doerfer) <= 1:
                    r['t'] = n; stats['grenze'] += 1; continue
                # Ortschaft mit mehreren Dörfern: Siedlung mit genau einem dieser Dörfer, sonst nächstes Dorf
                cand = [p for p in (find_siedlung(mid) or []) if p in doerfer]
                p = cand[0] if len(cand) == 1 else nearest_place(mid, doerfer)
                r['t'] = p['n']; r['ortschaft'] = n; stats['grenze+dorf'] += 1; continue
        # 2.
        if addr:
            votes = Counter(addr[i][3] for i in atree.query(r['line'].buffer(ADDR_RADIUS), predicate='intersects')
                            if addr[i][2] == r['n'])
            if votes:
                (best, c), = votes.most_common(1)
                if c >= 0.7 * sum(votes.values()):
                    r['t'] = best; stats['adresse'] += 1; continue
        # 3.
        cand = find_siedlung(mid)
        if cand:
            p = cand[0] if len(cand) == 1 else nearest_place(mid, cand)
            r['t'] = p['n']; stats['siedlung'] += 1; continue
        # 4.
        r['t'] = nearest_place(mid, pl)['n']; stats['mitte'] += 1

    # Einzelhöfe/Mini-Weiler (weniger als MIN_TEIL Straßennamen ohne Feld-/Fußwege) dem umgebenden
    # Ortsteil zuschlagen: der Ortschaft, in deren Grenze sie liegen, sonst dem nächsten größeren Ort
    names = defaultdict(set)
    for r in ways:
        if r['h'] not in PATHS:
            names[r['t']].add(r['n'])
    big = {t for t, v in names.items() if len(v) >= MIN_TEIL}
    big_places = [p for p in pl if p['n'] in big]
    for r in ways:
        if r['t'] not in big:
            if r.get('ortschaft'):
                r['t'] = r['ortschaft']
            elif big_places:
                r['t'] = nearest_place(r['mid'], big_places)['n']
            stats['hof→ortsteil'] += 1
        r.pop('ortschaft', None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('pbf')
    ap.add_argument('outdir')
    ap.add_argument('--prefix', default='bw')
    ap.add_argument('--land', default='Baden-Württemberg')
    args = ap.parse_args()

    log('1/4 Grenzen, Orte, Adressen und Flächen lesen …')
    ah = AreaHandler(args.land)
    ah.apply_file(args.pbf, locations=True, idx='flex_mem')
    if not ah.land:
        sys.exit(f'Landesgrenze "{args.land}" nicht gefunden.')
    land = shapely.unary_union(ah.land)
    shapely.prepare(land)
    gem = [g for g in ah.gemeinden if land.contains(g['geom'].representative_point())]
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
    seen = set()
    for g in gem:
        if g['id'] in seen:
            g['id'] = g['id'] + '-' + str(len(seen))
        seen.add(g['id'])
    log(f'  {len(gem)} Gemeinden, {len(ah.kreise)} Kreise, {len(ah.plz)} PLZ-Gebiete, {len(ah.places)} Orte, '
        f'{len(ah.teilflaechen)} Teilort-Flächen, {len(ah.addr)} Adressen mit Teilort, {len(ah.landuse)} bebaute Flächen')

    find_gem = lookup(list(range(len(gem))), [g['geom'] for g in gem])
    find_plz = lookup([p for p, _ in ah.plz], [g for _, g in ah.plz]) if ah.plz else (lambda p: None)

    # Orte, Flächen und Adressen auf die Gemeinden verteilen
    places_by_gem = defaultdict(list)
    for p in ah.places:
        pt = Point(p['lon'], p['lat'])
        g = find_gem(pt)
        if g is None:
            continue
        pc = find_plz(pt)
        places_by_gem[g].append(dict(p, p=pc) if pc else p)
    gem_tree = STRtree([g['geom'] for g in gem])
    flaechen_by_gem, landuse_by_gem, addr_by_gem = defaultdict(list), defaultdict(list), defaultdict(list)
    for n, geom in ah.teilflaechen:
        for i in gem_tree.query(geom, predicate='intersects'):
            flaechen_by_gem[int(i)].append((n, geom))
    for geom in ah.landuse:
        g = find_gem(geom.representative_point())
        if g is not None:
            landuse_by_gem[g].append(geom)
    for a in ah.addr:
        g = find_gem(Point(a[0], a[1]))
        if g is not None:
            addr_by_gem[g].append(a)
    del ah.landuse, ah.addr

    log('2/4 Straßen zuordnen …')
    wh = WayHandler(find_gem, find_plz)
    wh.apply_file(args.pbf, locations=True, idx='flex_mem')
    log(f'  {wh.n} Straßenabschnitte mit Namen')

    log('3/4 Teilorte bestimmen …')
    stats = Counter()
    for i, g in enumerate(gem):
        if wh.ways.get(i):
            assign_teilorte(g, wh.ways[i], places_by_gem.get(i, []), flaechen_by_gem.get(i, []),
                            addr_by_gem.get(i, []), landuse_by_gem.get(i, []), stats)
    total_w = sum(stats.values()) or 1
    log('  Zuordnung: ' + ', '.join(f'{k} {v} ({100 * v / total_w:.0f} %)' for k, v in stats.most_common()))

    log('4/4 Dateien schreiben …')
    outdir = os.path.join(args.outdir, args.prefix)
    if os.path.isdir(outdir):
        shutil.rmtree(outdir)
    os.makedirs(outdir)
    today = datetime.date.today().isoformat()
    index, total = [], 0
    sep = (',', ':')
    for i, g in sorted(enumerate(gem), key=lambda x: x[1]['name']):
        ways = wh.ways.get(i)
        if not ways:
            continue
        places = places_by_gem.get(i, [])
        rel = f'{args.prefix}/{g["id"]}.json'
        streets = [{k: r[k] for k in ('n', 'h', 'p', 't', 'g') if k in r} for r in ways]
        doc = {'name': g['name'], 'kreis': g['kreis'], 'source': '© OpenStreetMap-Mitwirkende, ODbL',
               'places': places, 'streets': streets}
        body = json.dumps(doc, ensure_ascii=False, separators=sep)
        with open(os.path.join(args.outdir, rel), 'w', encoding='utf-8') as f:
            f.write(body)
        total += len(body.encode())
        plz = sorted({r.get('p') for r in ways} - {None})
        teile = {r['t'] for r in ways} | {p['n'] for p in places if p['t'] != 'city'}
        aliases = sorted(teile - {g['name']})
        # häufigste PLZ je Teilort (für die Autovervollständigung, z. B. "72829 Kohlstetten")
        tp = defaultdict(Counter)
        for r in ways:
            if r.get('p'):
                tp[r['t']][r['p']] += 1
        teilplz = {t: c.most_common(1)[0][0] for t, c in sorted(tp.items())}
        index.append({'name': g['name'], 'kreis': g['kreis'], 'file': rel, 'plz': plz, 'aliases': aliases,
                      'teilplz': teilplz})

    with open(os.path.join(args.outdir, 'index.json'), 'w', encoding='utf-8') as f:
        json.dump({'updated': today, 'region': args.land, 'gemeinden': index}, f, ensure_ascii=False, separators=sep)
    log(f'Fertig: {len(index)} Gemeinden, {total / 1e6:.1f} MB')


if __name__ == '__main__':
    main()
