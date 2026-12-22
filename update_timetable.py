#!/usr/bin/env python3
"""関東鉄道の公式PDFから、つくぷらが読む時刻表JSONを作る。

- 20260324_bus.json        … つくばセンターを出て戻る便(1便29停車)。URLがアプリに埋まっているので名前は変えない。
- 20261002_bus_extra.json  … 第三エリア前始発・止まりの便。1便の停車数が違い、上のファイルに混ぜると
                             アプリの復路除外(停車数が揃う前提)が壊れるので分ける。

公式の時刻があるのは8停留所。残りは TEMPLATE の間隔で比例配分する(端数切り捨て=遅く案内しない)。
PDFの形が変わった・便数が急に変わったときは、何も書かずに失敗する。
使い方: update_timetable.py [PDFのパス](省略時は取得)   要 pdftotext(poppler-utils)
"""
import json, re, subprocess, sys, tempfile, urllib.request
from datetime import datetime, timezone

URL = 'https://www.kantetsu.co.jp/cms/wp-content/themes/kr/pdf/bus/timetable_files/tc/tc03.pdf'
BASE, EXTRA = '20260324_bus.json', '20261002_bus_extra.json'

TEMPLATE = {
    'right': [('tsukuba_center', 0), ('azuma_elem', 1), ('kasuga', 2), ('medical_center_front', 3), ('daigaku_byoin_east', 4),
              ('oikoshi', 5), ('hirasuna', 6), ('tsukuba_west', 8), ('daigaku_kaikan', 9), ('dai1_area', 10), ('dai3_area', 11),
              ('rikuiki_env', 12), ('nourin_center', 13), ('ichinoya', 14), ('botanical_garden', 15), ('tara_center', 16),
              ('tsukuba_chuo', 17), ('daigaku_koen', 17), ('matsumi', 18), ('amakubo_3', 19), ('gasshukujo', 20), ('amakuboike', 21),
              ('amakubo_2', 22), ('oikoshi_east', 23), ('medical_center', 24), ('medical_center_front', 25), ('kasuga', 26),
              ('azuma_elem', 27), ('tsukuba_center', 30)],
    'left': [('tsukuba_center', 0), ('azuma_elem', 1), ('kasuga', 2), ('medical_center_front', 3), ('medical_center', 4),
             ('oikoshi_east', 5), ('amakubo_2', 6), ('amakuboike', 7), ('gasshukujo', 8), ('amakubo_3', 9), ('matsumi', 10),
             ('daigaku_koen', 11), ('tsukuba_chuo', 12), ('tara_center', 13), ('botanical_garden', 14), ('ichinoya', 15),
             ('nourin_center', 16), ('rikuiki_env', 17), ('dai3_area', 18), ('dai1_area', 19), ('daigaku_kaikan', 20),
             ('tsukuba_west', 20), ('hirasuna', 21), ('oikoshi', 22), ('daigaku_byoin_east', 23), ('medical_center_front', 24),
             ('kasuga', 25), ('azuma_elem', 26), ('tsukuba_center', 30)],
}
# 公式PDFの列の順 = TEMPLATE の何番目か
COLS = {'right': [0, 4, 10, 13, 16, 24, 28], 'left': [0, 4, 12, 15, 18, 24, 28]}


def fill(route, idx, times):
    """公式の時刻(TEMPLATE の idx 番目 = times)の間を埋めて、停車の一覧にする。"""
    tpl, out = TEMPLATE[route], []
    for (i, a), (j, b) in zip(zip(idx, times), zip(idx[1:], times[1:])):
        for k in range(i, j):
            out.append((tpl[k][0], a + (b - a) * (tpl[k][1] - tpl[i][1]) // (tpl[j][1] - tpl[i][1])))
    return out + [(tpl[idx[-1]][0], times[-1])]


def parse(pdf):
    """({曜日区分: {方向: [便]}}, [(曜日区分, 方向, 注記, 便)], 改正日)"""
    pages = subprocess.run(['pdftotext', '-layout', pdf, '-'], check=True, capture_output=True, text=True).stdout.split('\f')
    full, short, rev = {}, [], None
    for page, day, mark in ((pages[0], 'weekday', '【平日】'), (pages[1], 'weekendHoliday', '【土日祝日】')):
        assert mark in page and '筑波大学循環(右回り)' in page.replace('（', '(').replace('）', ')'), 'PDFのページ構成が変わった'
        r = re.search(r'(\d{4})年(\d{1,2})月(\d{1,2})日改正', page)
        rev = '%s-%02d-%02d' % (r[1], int(r[2]), int(r[3]))
        full[day] = {'right': [], 'left': []}
        for line in page.splitlines():
            m = list(re.finditer(r'(\d{1,2}):(\d{2})', line))
            if not m:
                continue
            t = [int(x[1]) * 60 + int(x[2]) for x in m]
            # 右回りは2列目(病院東)がセンターのすぐ隣、左回りは右半分に離れている
            if len(t) == 7:
                route = 'right' if m[1].start() < 25 else 'left'
                full[day][route].append(fill(route, COLS[route], t))
            elif '始発' in line and len(t) == 5:
                short.append((day, 'right', '第三エリア前始発', fill('right', COLS['right'][2:], t)))
            elif '始発' in line and len(t) == 3:
                short.append((day, 'left', '第三エリア前始発', fill('left', COLS['left'][4:], t)))
            elif '止' in line and len(t) == 5:
                short.append((day, 'left', '第三エリア前止まり', fill('left', COLS['left'][:5], t)))
            else:
                raise SystemExit('読めない行: ' + line.strip())
            assert t == sorted(t) and t[-1] - t[0] <= 60, '時刻の並びがおかしい: ' + line.strip()
    return full, short, rev


CENTER_SIDE = 4  # 便の先頭と末尾の4停車は、センター側の同じ停留所を2回通る


def cap_returns(trips):
    """前の便が戻ってくる前に次の便が出る時間帯は、アプリが復路を発車と取り違える。
    復路はアプリで表示しないので、次の便の発車時刻まで繰り上げて取り違えを防ぐ。"""
    for trip in trips:
        for i in range(len(trip) - CENTER_SIDE, len(trip)):
            stop, t = trip[i]
            for nxt in trips:
                out = dict(nxt[:CENTER_SIDE])[stop]
                if out < t < nxt[CENTER_SIDE][1]:
                    trip[i] = (stop, out)
    return trips


def app_departures(entries):
    """アプリ(bus_impl.dart の dropReturnLegs)と同じ判定。自己検査に使う。"""
    by = {}
    for e in entries:
        by.setdefault(e['stopId'], []).append(e['minuteOfDay'])
    n = min(map(len, by.values()))
    assert all(len(v) in (n, 2 * n) for v in by.values())
    first = [min(v[k] for v in by.values() if len(v) == n) for k in range(n)]
    res = {}
    for s, v in by.items():
        if len(v) == n:
            res[s] = v
            continue
        used, res[s] = set(), []
        for f in first:
            i = max(i for i, t in enumerate(v) if t < f and i not in used)
            used.add(i)
            res[s].append(v[i])
    return res


def build(pdf, old):
    full, short, rev = parse(pdf)
    base = {}
    for day, routes in full.items():
        base[day] = {}
        for route, trips in routes.items():
            before = len(old[day][route]) / 29
            assert before * .7 <= len(trips) <= before * 1.5, f'{day} {route} の便数が {before:.0f} から {len(trips)} に急変'
            outbound = {i: [trip[i] for trip in trips] for i in range(29 - CENTER_SIDE)}
            stops = [{'stopId': s, 'minuteOfDay': t, 'route': route} for trip in cap_returns(trips) for s, t in trip]
            base[day][route] = sorted(stops, key=lambda e: e['minuteOfDay'])
            shown = app_departures(base[day][route])
            for col in outbound.values():
                assert shown[col[0][0]] == [t for _, t in col], f'{day} {route} {col[0][0]}: アプリの表示が公式とずれる'
    extra = []
    for day, route, note, trip in short:
        stops = [{'stopId': s, 'minuteOfDay': t} for s, t in trip]
        same = next((x for x in extra if x['route'] == route and x['stops'] == stops), None)
        if same:
            same['days'].append(day)
        else:
            extra.append({'days': [day], 'route': route, 'note': note, 'stops': stops})
    return base, {'revision': rev, 'source': [URL], 'trips': extra}


def save(path, body):
    try:
        old = json.load(open(path))
    except FileNotFoundError:
        old = {}
    if {k: v for k, v in old.items() if k != 'lastUpdated'} == body:
        return print(path, '変更なし')
    now = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(json.dumps({'lastUpdated': now, **body}, ensure_ascii=False, indent=2) + '\n')
    print(path, '更新')


if __name__ == '__main__':
    if len(sys.argv) > 1:
        pdf = sys.argv[1]
    else:
        pdf = tempfile.mkstemp(suffix='.pdf')[1]
        req = urllib.request.Request(URL, headers={'User-Agent': 'tsukuba-plus-timetable'})
        open(pdf, 'wb').write(urllib.request.urlopen(req, timeout=60).read())
    base, extra = build(pdf, json.load(open(BASE)))
    save(BASE, base)
    save(EXTRA, extra)
    print({d: {r: len(v) // 29 for r, v in x.items()} for d, x in base.items()}, '区間便', len(extra['trips']), '改正', extra['revision'])
