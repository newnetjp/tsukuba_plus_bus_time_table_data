#!/usr/bin/env python3
"""つくば市・土浦市のコミュニティバス(GTFS、CC BY 4.0)と筑波大学循環(関東鉄道の公式PDF)を
1つの city.json にまとめる。https://newnet.jp/tsukuba-plus/city/ が読む。

GTFS は GTFS データリポジトリ(https://gtfs-data.jp/)から取得。つくば市の zip は中身が .csv の変則形式。
使い方: build_city.py [循環バスのPDF]
"""
import csv, gzip, io, json, sys, tempfile, urllib.request, zipfile
from datetime import date, datetime, timedelta, timezone
import update_timetable as loop

API = 'https://api.gtfs-data.jp/v2/files?pref=8'
FEEDS = {'TSUKUBUS': 'つくバス', 'TSUKUBANEGO': 'つくばね号', 'tsuchimarubus': 'つちまるバス'}
# 筑波大学循環の停留所: 名前、英語、位置(OpenStreetMap、ODbL)
LOOP_STOPS = {
    'tsukuba_center': ('つくばセンター（つくば駅）', 'Tsukuba Center (Tsukuba Sta.)', 36.08272, 140.11215),
    'azuma_elem': ('吾妻小学校前', 'Azuma Elementary School', 36.08522, 140.10900),
    'kasuga': ('筑波大学春日エリア前', 'Univ. of Tsukuba Kasuga Area', 36.08759, 140.10745),
    'medical_center_front': ('筑波メディカルセンター前', 'Tsukuba Medical Center', 36.09052, 140.10544),
    'daigaku_byoin_east': ('筑波大学病院東', 'Univ. of Tsukuba Hospital East', 36.09315, 140.10386),
    'oikoshi': ('追越学生宿舎前', 'Oikoshi Student Residence', 36.09551, 140.10286),
    'hirasuna': ('平砂学生宿舎前', 'Hirasuna Student Residence', 36.09768, 140.10216),
    'tsukuba_west': ('筑波大学西', 'Univ. of Tsukuba West', 36.10344, 140.10149),
    'daigaku_kaikan': ('大学会館前', 'University Hall', 36.10482, 140.10121),
    'dai1_area': ('第一エリア前', 'Area 1', 36.10792, 140.09990),
    'dai3_area': ('第三エリア前', 'Area 3', 36.11021, 140.09856),
    'rikuiki_env': ('虹の広場', 'Niji-no-Hiroba', 36.11406, 140.09713),
    'nourin_center': ('農林技術センター', 'Agricultural and Forestry Research Center', 36.11859, 140.09616),
    'ichinoya': ('一の矢学生宿舎前', 'Ichinoya Student Residence', 36.11945, 140.09911),
    'botanical_garden': ('大学植物見本園', 'University Botanical Garden', 36.11615, 140.10205),
    'tara_center': ('TARAセンター前', 'TARA Center', 36.11301, 140.10236),
    'tsukuba_chuo': ('筑波大学中央', 'Univ. of Tsukuba Central', 36.11136, 140.10355),
    'daigaku_koen': ('大学公園', 'University Park', 36.10995, 140.10402),
    'matsumi': ('松美池', 'Matsumi Pond', 36.10811, 140.10431),
    'amakubo_3': ('天久保三丁目', 'Amakubo 3-chome', 36.10644, 140.10562),
    'gasshukujo': ('合宿所', 'Gasshukujo (Training Camp)', 36.10374, 140.10671),
    'amakuboike': ('天久保池', 'Amakubo Pond', 36.10070, 140.10608),
    'amakubo_2': ('天久保二丁目', 'Amakubo 2-chome', 36.09738, 140.10609),
    'oikoshi_east': ('追越宿舎東', 'Oikoshi Residence East', 36.09457, 140.10674),
    'medical_center': ('メディカルセンター病院', 'Medical Center Hospital', 36.09240, 140.10581),
}


def get(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'tsukuba-plus-timetable'})
    raw = urllib.request.urlopen(req, timeout=60).read()
    return gzip.decompress(raw) if raw[:2] == b'\x1f\x8b' else raw  # このAPIは常に gzip で返す


def mins(t):
    h, m = t.split(':')[:2]
    return int(h) * 60 + int(m)


def read_zip(raw):
    z = zipfile.ZipFile(io.BytesIO(raw))
    return {n.rsplit('.', 1)[0]: list(csv.DictReader(io.StringIO(z.read(n).decode('utf-8-sig')))) for n in z.namelist()}


def services(g):
    """{service_id: 運行日の集合}"""
    out = {}
    for c in g.get('calendar') or []:
        d, end = (datetime.strptime(c[k], '%Y%m%d').date() for k in ('start_date', 'end_date'))
        days = out.setdefault(c['service_id'], set())
        names = ('monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday')
        while d <= end:
            if c[names[d.weekday()]] == '1':
                days.add(d)
            d += timedelta(1)
    for c in g.get('calendar_dates') or []:
        d, days = datetime.strptime(c['date'], '%Y%m%d').date(), out.setdefault(c['service_id'], set())
        (days.add if c['exception_type'] == '1' else days.discard)(d)
    return out


class City:
    def __init__(self):
        self.stops, self.idx, self.routes, self.trips, self.svc, self.src = [], {}, [], [], [], []

    def stop(self, name, en, kana, lat, lon):
        """同じ名前は1つの停留所として扱う(上りと下りの乗り場をまとめる)。"""
        if name not in self.idx:
            self.idx[name] = len(self.stops)
            self.stops.append([name, en, kana, round(lat, 5), round(lon, 5)])
        return self.idx[name]

    def add_gtfs(self, meta):
        g, net = read_zip(get(meta['file_url'])), FEEDS[meta['feed_id']]
        tr = {}
        for t in g.get('translations') or []:
            key = t.get('field_value') or t.get('record_id') or ''
            tr[(t['field_name'], key, t.get('language'))] = t['translation']
        by_id = {}
        for s in g['stops']:
            if s.get('location_type') in ('1', '2'):
                continue
            look = lambda lang: tr.get(('stop_name', s['stop_name'], lang)) or tr.get(('stop_name', s['stop_id'], lang)) or ''
            by_id[s['stop_id']] = self.stop(s['stop_name'], ' '.join((look('en') or s['stop_name']).split()), look('ja-Hrkt'), float(s['stop_lat']), float(s['stop_lon']))
        route = {}
        for r in g['routes']:
            ja = (r['route_long_name'] or r['route_short_name']).replace('　', ' ')
            raw = r['route_long_name'] or r['route_short_name']
            en = next((v for (f, k, l), v in tr.items() if l == 'en' and f.startswith('route') and k in (raw, r['route_id'])), ja)
            en = {'つくばね号': 'Tsukubane-go'}.get(en, en)
            route[r['route_id']] = len(self.routes)
            self.routes.append([net, ja, en.replace('　', ' '), '#' + (r.get('route_color') or '555555'), []])
        svc = {}
        for sid, days in services(g).items():
            svc[sid] = len(self.svc)
            self.svc.append(days)
        times = {}
        for t in g['stop_times']:
            times.setdefault(t['trip_id'], []).append((int(t['stop_sequence']), by_id[t['stop_id']], mins(t['departure_time'] or t['arrival_time'])))
        for t in g['trips']:
            seq = [(s, m) for _, s, m in sorted(times[t['trip_id']])]
            self.trips.append((route[t['route_id']], svc[t['service_id']], seq))
        self.src.append({'name': net, 'owner': meta['organization_name'], 'license': 'CC BY 4.0', 'url': meta['feed_page_url'],
                         'from': meta['file_from_date'], 'to': meta['file_to_date']})
        return g

    def add_loop(self, pdf, holidays, start, end):
        full, short, rev = loop.parse(pdf)
        ids = {k: self.stop(n, en, '', la, lo) for k, (n, en, la, lo) in LOOP_STOPS.items()}
        day_sets = {'weekday': set(), 'weekendHoliday': set()}
        d = start
        while d <= end:
            day_sets['weekendHoliday' if d.weekday() >= 5 or d in holidays else 'weekday'].add(d)
            d += timedelta(1)
        svc = {}
        for k, v in day_sets.items():
            svc[k] = len(self.svc)
            self.svc.append(v)
        rt = {}
        for r, ja, en in (('right', '筑波大学循環 右回り', 'Univ. of Tsukuba Loop (clockwise)'), ('left', '筑波大学循環 左回り', 'Univ. of Tsukuba Loop (counterclockwise)')):
            official = {loop.TEMPLATE[r][i][0] for i in loop.COLS[r]}
            rt[r] = len(self.routes)
            self.routes.append(['筑波大学循環', ja, en, '#6d28d9', [ids[k] for k in ids if k not in official]])  # 最後は推定時刻の停留所
        for day, routes in full.items():
            for r, trips in routes.items():
                self.trips += [(rt[r], svc[day], [(ids[s], t) for s, t in trip]) for trip in trips]
        self.trips += [(rt[r], svc[day], [(ids[s], t) for s, t in trip]) for day, r, _, trip in short]
        self.src.append({'name': '筑波大学循環', 'owner': '関東鉄道', 'url': loop.URL, 'revision': rev})

    def dump(self, start, end):
        days, d = {}, start
        while d <= end:
            days[d.isoformat()] = [i for i, s in enumerate(self.svc) if d in s]
            d += timedelta(1)
        for r, s, seq in self.trips:
            assert len(seq) >= 2 and all(a[1] <= b[1] for a, b in zip(seq, seq[1:])), '時刻が逆順'
        return {'sources': self.src, 'stops': self.stops, 'routes': self.routes, 'days': days,
                'trips': [[r, s, [x for p in seq for x in p]] for r, s, seq in self.trips]}


if __name__ == '__main__':
    pdf = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkstemp(suffix='.pdf')[1]
    if len(sys.argv) < 2:
        open(pdf, 'wb').write(get(loop.URL))
    raw = get(API)
    metas = {m['feed_id']: m for m in json.loads(raw)['body']}
    city, today = City(), datetime.now(timezone(timedelta(hours=9))).date()
    start = today - timedelta(1)
    end = start + timedelta(200)
    holidays = set()
    for f in FEEDS:
        g = city.add_gtfs(metas[f])
        if f == 'TSUKUBUS':  # 祝日は、つくば市のデータで平日ダイヤが運休になる日とする
            holidays = {datetime.strptime(c['date'], '%Y%m%d').date() for c in g['calendar_dates'] if c['exception_type'] == '2'}
    city.add_loop(pdf, holidays, start, end)
    out = city.dump(start, end)
    per = {n: sum(out['routes'][t[0]][0] == n for t in out['trips']) for n in {r[0] for r in out['routes']}}
    assert all(per[n] >= 20 for n in per) and len(per) == 4, per
    body = json.dumps(out, ensure_ascii=False, separators=(',', ':'))
    open('city.json', 'w', encoding='utf-8').write(body + '\n')
    print('city.json', len(body) // 1024, 'KB', '停留所', len(out['stops']), '便', per)
