# -*- coding: utf-8 -*-
import sys, io, json, collections, datetime, os, subprocess
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
J = json.load(open('agg.json', encoding='utf-8'))
# test と void(オーナー確認で記録から外した伝票)はどの集計にも入れない
O = [o for o in J['orders'] if o['bucket'] not in ('test', 'void')]
# 卸売を除いた版も同じロジックで作る(画面のチェックボックスで切り替える)
EXCL_WH = os.environ.get('EXCLUDE_WH') == '1'
if EXCL_WH:
    O = [o for o in O if o['seg'] != u'卸売']
sales = [o for o in O if o['bucket'] == 'sales']
canc = [o for o in O if o['bucket'] == 'cancelled']
retn = [o for o in O if o['bucket'] == 'returned']
lost = canc + retn
unpaid = [o for o in O if o['pay'] == 'Unpaid']
R2 = lambda x: round(x + 1e-9, 2)
JOIN = ' / '

# 販売記録スプレッドシート(Drive)と突き合わせた地域。無い注文は「記録なし」。
try:
    _RG = json.load(open('regions.json', encoding='utf-8'))
    REGION, REGION_ORDER = _RG['regions'], _RG['meta']['order']
    REGION_BUILT = _RG['meta']['built']
except (IOError, OSError, ValueError):
    REGION, REGION_ORDER, REGION_BUILT = {}, [], None
NOREG = u'不明'          # シートに行が無い注文も、From が読めない注文とまとめて「不明」


def region(o):
    r = REGION.get(o['order_id'])
    return r['grp'] if r else NOREG


def region_en(o):
    r = REGION.get(o['order_id'])
    return r['en'] if r else 'Unknown'


def items_str(o, skip_fee=False):
    out = []
    for i in o['items']:
        if skip_fee and i['cat'] == 'fee':
            continue
        s = i['size'] or ''
        nm = (i['model'] + ' ' + s).strip()
        if i['qty'] < 0:
            nm += u'(返品)'          # 返品・交換で戻ってきた行。点数からは差し引き済み
        out.append(nm)
    return JOIN.join(out)


def block(gs):
    return dict(orders=len(gs), rev=R2(sum(o['total'] for o in gs)),
                units=sum(o['units'] for o in gs), shoe_units=sum(o['shoe_units'] for o in gs),
                vff_units=sum(o['vff_units'] for o in gs))


def isoff(o):
    return o['seg'].startswith(u'オフライン')      # 店舗


def ison(o):
    return o['seg'] == u'オンライン'               # Shopee / Lazada / 直販


def iswh(o):
    return o['seg'] == u'卸売'                     # 法人向け。1件で桁が違うので必ず分ける

# exclude: 会期中でも会場ではない伝票。#1 は同じ日に JB 店も開けていたので、
# 店で売れた3伝票をオーナーが特定して除いている(2026-11-19 Keisuke)。
EVENTS = [
    dict(id='kl1', label=u'KL ポップアップ #1',
         place=u'クアラルンプール', start='2026-08-27', end='2026-08-27',
         exclude=['100', '101', '102'],
         note=u'同日の JB 店の3伝票(#100 ソックス・#101 V-Soul・#102 Trailope)を除いた数字です'),
    dict(id='kl2', label=u'KL ポップアップ #2',
         place=u'クアラルンプール', start='2026-11-13', end='2026-11-15',
         note=u'会期中のオフライン伝票はすべて会場。JB 店の営業分は含みません'),
]



def isev(o):
    """イベント会場の伝票か。月別・週別で店舗と色を分けるため、集計の手前で要る。"""
    if not isoff(o):
        return False
    return any(e['start'] <= o['date'] <= e['end']
               and o['order_id'] not in (e.get('exclude') or ())
               for e in EVENTS)



# データ基準日。エクスポートは注文のあった日しか教えてくれないので、
# 「この日まで確認済み(売上ゼロの日を含む)」をここに置く。
# データの最終日がこれより後ならデータ側を採るので、更新を忘れても短くはならない。
ASOF = os.environ.get('ASOF', '2026-12-21')      # 12/22 のエクスポートで 12/21 まで確認済み

d0 = datetime.date(*map(int, min(o['date'] for o in O).split('-')))
d1 = max(datetime.date(*map(int, max(o['date'] for o in O).split('-'))),
         datetime.date(*map(int, ASOF.split('-'))))
days = (d1 - d0).days + 1
alldates = [(d0 + datetime.timedelta(n)).isoformat() for n in range(days)]

dsale = collections.defaultdict(lambda: dict(off=0.0, on=0.0, wh=0.0, o_off=0, o_on=0, o_wh=0,
                                             units=0, shoe=0, vff=0, whu=0))
for o in sales:
    k = dsale[o['date']]
    if isoff(o):
        k['off'] += o['total']; k['o_off'] += 1
    elif iswh(o):
        k['wh'] += o['total']; k['o_wh'] += 1; k['whu'] += o['units']
    else:
        k['on'] += o['total']; k['o_on'] += 1
    k['units'] += o['units']
    k['shoe'] += o['shoe_units']
    k['vff'] += o['vff_units']
dlost = collections.Counter()
for o in lost:
    dlost[o['date']] += o['total']
dline = collections.Counter()
dinv = collections.Counter()
dlostn = collections.Counter()
for o in sales:
    dline[o['date']] += o['n_lines']
    if o['invoice'].strip():
        dinv[o['date']] += 1
for o in lost:
    dlostn[o['date']] += 1
daily = [dict(date=d, off=R2(dsale[d]['off']), on=R2(dsale[d]['on']), wh=R2(dsale[d]['wh']),
              orders=dsale[d]['o_off'] + dsale[d]['o_on'] + dsale[d]['o_wh'],
              off_orders=dsale[d]['o_off'], on_orders=dsale[d]['o_on'], wh_orders=dsale[d]['o_wh'],
              units=dsale[d]['units'], shoe_units=dsale[d]['shoe'], vff_units=dsale[d]['vff'],
              wh_units=dsale[d]['whu'],
              lines=dline.get(d, 0), invoices=dinv.get(d, 0),
              lost=R2(dlost.get(d, 0)), lostn=dlostn.get(d, 0)) for d in alldates]


# --- 期間定義: 開業週は 7/17(金)〜7/26(日)、以降は月曜起点の週次 ---------------
WEEKS = [
    (u'W1', u'開業週', '2026-07-17', '2026-07-26'),
    (u'W2', u'第2週',  '2026-07-27', '2026-08-02'),
    (u'W3', u'第3週',  '2026-08-03', '2026-08-09'),
    (u'W4', u'第4週',  '2026-08-10', '2026-08-16'),
    (u'W5', u'第5週',  '2026-08-17', '2026-08-23'),
    (u'W6', u'第6週',  '2026-08-24', '2026-08-30'),
    (u'W7', u'第7週',  '2026-08-31', '2026-09-06'),
    (u'W8', u'第8週',  '2026-09-07', '2026-09-13'),
    (u'W9', u'第9週',  '2026-09-14', '2026-09-20'),
    (u'W10', u'第10週', '2026-09-21', '2026-09-27'),
    (u'W11', u'第11週', '2026-09-28', '2026-10-04'),
    (u'W12', u'第12週', '2026-10-05', '2026-10-11'),
    (u'W13', u'第13週', '2026-10-12', '2026-10-18'),
    (u'W14', u'第14週', '2026-10-19', '2026-10-25'),
    (u'W15', u'第15週', '2026-10-26', '2026-11-01'),
    (u'W16', u'第16週', '2026-11-02', '2026-11-08'),
    (u'W17', u'第17週', '2026-11-09', '2026-11-15'),
    (u'W18', u'第18週', '2026-11-16', '2026-11-22'),
    (u'W19', u'第19週', '2026-11-23', '2026-11-29'),
    (u'W20', u'第20週', '2026-11-30', '2026-12-06'),
    (u'W21', u'第21週', '2026-12-07', '2026-12-13'),
    (u'W22', u'第22週', '2026-12-14', '2026-12-20'),
    (u'W23', u'第23週', '2026-12-21', '2026-12-27'),
]
MONTHS = [
    (u'2026-07', u'2026年7月', '2026-07-17', '2026-07-31', u'開業月(7/17〜)'),
    (u'2026-08', u'2026年8月', '2026-08-01', '2026-08-31', u''),
    (u'2026-09', u'2026年9月', '2026-09-01', '2026-09-30', u''),
    (u'2026-10', u'2026年10月', '2026-10-01', '2026-10-31', u''),
    (u'2026-11', u'2026年11月', '2026-11-01', '2026-11-30', u''),
    (u'2026-12', u'2026年12月', '2026-12-01', '2026-12-31', u'進行中'),
]
LAST = d1.isoformat()


# --- 店舗の休業日 -------------------------------------------------------------
# 開業直後(7/17〜7/26)は連日営業。7/27・7/28 が最初の休業で、8月以降は毎週月・火。
WEEKLY_CLOSED_FROM = datetime.date(2026, 8, 1)
EXTRA_CLOSED = {datetime.date(2026, 7, 27), datetime.date(2026, 7, 28)}


def is_closed(d):
    if d in EXTRA_CLOSED:
        return True
    if d >= WEEKLY_CLOSED_FROM:
        return d.weekday() in (0, 1)      # 月・火
    return False


closed_days = [(d0 + datetime.timedelta(n)).isoformat()
               for n in range(days) if is_closed(d0 + datetime.timedelta(n))]


def invnum(o):
    try:
        return int(o['invoice'].split('-')[1])
    except (IndexError, ValueError):
        return None


def period_stats(a, b):
    s = [o for o in sales if a <= o['date'] <= b]
    l = [o for o in lost if a <= o['date'] <= b]
    u = [o for o in unpaid if a <= o['date'] <= b]
    so = [o for o in s if isoff(o)]
    se = [o for o in so if isev(o)]          # 店舗の内数。引かずに別建てで持つ
    sn = [o for o in s if ison(o)]
    sw = [o for o in s if iswh(o)]
    nums = [n for n in (invnum(o) for o in s) if n is not None]
    da = datetime.date(*map(int, a.split('-')))
    db = datetime.date(*map(int, b.split('-')))
    dbe = min(db, d1)
    span = (db - da).days + 1
    elapsed = max(0, (dbe - da).days + 1)
    act = len(set(o['date'] for o in s))
    biz = sum(1 for n in range((dbe - da).days + 1)
              if not is_closed(da + datetime.timedelta(n))) if dbe >= da else 0
    return dict(
        start=a, end=b, span=span, elapsed=elapsed, ongoing=(db > d1),
        off=R2(sum(o['total'] for o in so)), on=R2(sum(o['total'] for o in sn)),
        ev=R2(sum(o['total'] for o in se)), ev_orders=len(se),
        ev_units=sum(o['units'] for o in se),
        wh=R2(sum(o['total'] for o in sw)),
        rev=R2(sum(o['total'] for o in s)), orders=len(s), units=sum(o['units'] for o in s),
        off_orders=len(so), on_orders=len(sn), wh_orders=len(sw),
        off_units=sum(o['units'] for o in so), on_units=sum(o['units'] for o in sn),
        wh_units=sum(o['units'] for o in sw),
        shoe_units=sum(o['shoe_units'] for o in s),
        off_shoe_units=sum(o['shoe_units'] for o in so),
        vff_units=sum(o['vff_units'] for o in s),
        invoices=len(nums),                       # 伝票が発行された注文数
        no_invoice=len(s) - len(nums),            # 伝票番号なし(マーケットプレイス経由)
        inv_from=('INV-%d' % min(nums)) if nums else '—',
        inv_to=('INV-%d' % max(nums)) if nums else '—',
        lines=sum(o['n_lines'] for o in s),       # 明細行数
        unit_price=R2(sum(o['total'] for o in s) / sum(o['units'] for o in s)) if sum(o['units'] for o in s) else 0,
        aov=R2(sum(o['total'] for o in s) / len(s)) if s else 0,
        # 卸売は1件で桁が違うので客単価から外し、卸は1点あたりの単価で別に見る
        retail_aov=R2((sum(o['total'] for o in so) + sum(o['total'] for o in sn)) / (len(so) + len(sn)))
                   if (so or sn) else 0,
        wh_aov=R2(sum(o['total'] for o in sw) / len(sw)) if sw else 0,
        wh_unit_price=R2(sum(o['total'] for o in sw) / sum(o['units'] for o in sw))
                      if sum(o['units'] for o in sw) else 0,
        per_day=R2(sum(o['total'] for o in s) / elapsed) if elapsed else 0,
        biz_days=biz,                              # 経過分の店舗営業日数
        per_biz_day=R2(sum(o['total'] for o in s) / biz) if biz else 0,
        off_per_biz_day=R2(sum(o['total'] for o in so) / biz) if biz else 0,
        active_days=act,
        lost=R2(sum(o['total'] for o in l)), lostn=len(l),
        unpaid=R2(sum(o['total'] for o in u)), unpaidn=len(u))


weekly = [dict(id=i, label=lb, **period_stats(a, b)) for i, lb, a, b in WEEKS]
monthly = [dict(id=i, label=lb, note=nt, **period_stats(a, b)) for i, lb, a, b, nt in MONTHS]

CH_POS = u'POS(実店舗)'
# 並べたい順。固定リストだけで回していたため、新しいマーケットプレイス
# (Lazada の LazMall)がテーブルから丸ごと落ちた。残りはデータ側から拾う。
CHKNOWN = [CH_POS, 'Shopee', 'Lazada', u'Online(直販)', u'卸売']
CHSEG = {o['channel']: o['seg'] for o in O}
CHORDER = [c for c in CHKNOWN if c in CHSEG]
CHORDER += sorted(set(CHSEG) - set(CHORDER),
                  key=lambda c: -sum(o['total'] for o in sales if o['channel'] == c))


def channels_for(subset_sales, subset_lost):
    out = []
    for c in CHORDER:
        sc = [o for o in subset_sales if o['channel'] == c]
        lc = [o for o in subset_lost if o['channel'] == c]
        out.append(dict(name=c, seg=CHSEG[c].replace(u'(店舗)', ''),
                        lost_orders=len(lc), lost_rev=R2(sum(o['total'] for o in lc)),
                        invoices=sum(1 for o in sc if o['invoice'].strip()),
                        lines=sum(o['n_lines'] for o in sc), **block(sc)))
    return out


chan = channels_for(sales, lost)
channels_by_month = {'all': chan}
for mid, lab, a, b, nt in MONTHS:
    channels_by_month[mid] = channels_for(
        [o for o in sales if a <= o['date'] <= b],
        [o for o in lost if a <= o['date'] <= b])


def models_for(subset):
    d = collections.defaultdict(lambda: dict(rev=0.0, units=0, brand='', off=0.0, on=0.0, wh=0.0,
                                             off_units=0, on_units=0, wh_units=0, prices=[]))
    for o in subset:
        for it in o['items']:
            if it['cat'] in ('test', 'fee'):     # 送料は商品ではないのでモデル別には入れない
                continue
            m = d[it['model']]
            m['rev'] += it['total']
            m['units'] += it['qty']
            m['brand'] = it['brand']
            if isoff(o):
                m['off'] += it['total']; m['off_units'] += it['qty']
            elif iswh(o):
                m['wh'] += it['total']; m['wh_units'] += it['qty']
            else:
                m['on'] += it['total']; m['on_units'] += it['qty']
            if it['qty'] > 0:
                m['prices'].append(it['price'])
    return [dict(name=k, brand=v['brand'], rev=R2(v['rev']), units=v['units'],
                 off=R2(v['off']), on=R2(v['on']), wh=R2(v['wh']),
                 off_units=v['off_units'], on_units=v['on_units'], wh_units=v['wh_units'],
                 avg=R2(sum(v['prices']) / len(v['prices'])) if v['prices'] else 0)
            for k, v in sorted(d.items(), key=lambda x: -x[1]['rev'])]


models = models_for(sales)

# モデル別はプルダウンで月を切り替えるため、月ごとにも持たせる
models_by_month = {'all': models}
for mid, lab, a, b, nt in MONTHS:
    models_by_month[mid] = models_for([o for o in sales if a <= o['date'] <= b])

szW = collections.Counter(); szM = collections.Counter(); szO = collections.Counter()
for o in sales:
    for it in o['items']:
        if it['cat'] != 'shoes' or not it['size']:
            continue
        s = it['size']
        if s.startswith('W'):
            szW[s[1:]] += it['qty']
        elif s.startswith('M'):
            szM[s[1:]] += it['qty']
        else:
            szO[s] += it['qty']
def cmkey(k):
    try:
        return float(k.replace('cm', ''))
    except ValueError:
        return 999.0


sizes = dict(women=[dict(size=k, n=v) for k, v in sorted(szW.items())],
             men=[dict(size=k, n=v) for k, v in sorted(szM.items())],
             tabi=[dict(size=k, n=v) for k, v in sorted(szO.items(), key=lambda x: cmkey(x[0]))])

# 色が取れない明細も数える。黙って落とすと合計が点数と合わなくなる。
NOCOLOR = u'(色の記録なし)'
cc = collections.Counter()
for o in sales:
    for it in o['items']:
        if it['cat'] not in ('shoes', 'socks'):
            continue
        cc[it['color'] or NOCOLOR] += it['qty']
colors = [dict(name=k, n=v) for k, v in cc.most_common()]


def grp(gs, key):
    r = collections.defaultdict(lambda: dict(rev=0.0, orders=0, units=0))
    for o in gs:
        k = r[key(o)]
        k['rev'] += o['total']; k['orders'] += 1; k['units'] += o['units']
    return sorted([dict(name=n, rev=R2(v['rev']), orders=v['orders'], units=v['units'])
                   for n, v in r.items()], key=lambda x: -x['rev'])


states = grp(sales, lambda o: o['state'])
_ren = {}
for o in sales:
    _ren.setdefault(region(o), region_en(o))
regions = grp(sales, region)
for x in regions:
    x['en'] = _ren.get(x['name'], x['name'])
_ri = {n: i for i, n in enumerate(REGION_ORDER + [NOREG])}
regions.sort(key=lambda x: _ri.get(x['name'], 99))
# 地域も月で切り替えられるようにする。
# さらに「卸売を除く」「イベントを除く」の4通りを作り置きしておく。
# 1件で桁が違う卸売や、会場限りのイベントが混ざると、月ごとの地域シェアが
# その月だけ跳ねて比べられなくなるため、画面側のチェックで切り替える。
REGION_FILTERS = {
    'all':    lambda o: True,
    'nowh':   lambda o: not iswh(o),
    'noev':   lambda o: not isev(o),
    'nowhev': lambda o: not iswh(o) and not isev(o),
}


def _regions_of(gs):
    _g = grp(gs, region)
    for _x in _g:
        _x['en'] = _ren.get(_x['name'], _x['name'])
    _g.sort(key=lambda x: _ri.get(x['name'], 99))
    return _g


regions_sets = {}
for _fk, _ff in REGION_FILTERS.items():
    _src = [o for o in sales if _ff(o)]
    _d = {'all': _regions_of(_src)}
    for _mid, _lab, _a, _b, _nt in MONTHS:
        _d[_mid] = _regions_of([o for o in _src if _a <= o['date'] <= _b])
    regions_sets[_fk] = _d
regions_by_month = regions_sets['all']      # 既存の参照はそのまま(全部入り)
regions_meta = dict(built=REGION_BUILT, known=len([o for o in sales if o['order_id'] in REGION]),
                    total=len(sales),
                    known_rev=R2(sum(o['total'] for o in sales if o['order_id'] in REGION)))
# 販売記録シートの取り込み直し忘れを残らず出す。地域がついた注文の最終日より
# 後の注文が丸こと地域未設定なら、シートがこのエクスポートに追いついていない。
_rg_dates = [o['date'] for o in sales if o['order_id'] in REGION]
if _rg_dates:
    _rg_max = max(_rg_dates)
    _rg_new = sorted(o['order_id'] for o in sales
                     if o['order_id'] not in REGION and o['date'] > _rg_max)
    if _rg_new:
        print(u'!! %s より後の注文 %d 件に地域がありません: %s'
              % (_rg_max, len(_rg_new), ', '.join(_rg_new)))
        print(u'   Drive の販売記録シートを読み直して sheet_raw.txt を更新し、'
              u'parse_sheet → reconcile_regions → build_regions を回してください。')
# --- 決済方法はまず大分類。画面でクリックすると内訳が開く ---
# 新しい決済方法が出てきたらここに追加する。未登録は「その他」に落ちて集計時に警告が出る。
PAYGRP = [
    (u'QR決済', 'QR payment',
     ['RHB Duitnow', 'DuitNow QR', 'DUITNOW', 'GN_TNG_EBANK']),
    (u'カード', 'Card',
     ['Credit/Debit Card', 'Credit / Debit Card', 'Credit Card Installment',
      'Credit Card payments', 'MIXEDCARD', 'Apple Pay']),
    (u'現金', 'Cash', ['cash', 'Cash', 'CASH']),
    # マーケットプレイスのウォレット残高払い
    (u'電子ウォレット', 'E-wallet', ['ShopeePay Balance', 'ShopeePay', 'Touch n Go eWallet']),
    (u'銀行振込・ネットバンキング', 'Bank transfer / online banking',
     ['RHB bank transfer', 'Online Banking', 'MOLPAY_MAYBANK_ONLINE',
      'MOLPAY_CIMB_BANK_ONLINE']),
    # マーケットプレイスの後払い。入金はプラットフォームが立て替える
    (u'後払い(BNPL)', 'Buy now, pay later', ['SPayLater', 'PAY_LATER']),
]
PAYOTHER = (u'その他・未記録', 'Other / not recorded')
# 「その他」で良いと分かっているもの。GDEX は配送業者名で決済方法が不明なまま
PAYOTHER_OK = ['Barefoot Malaysia', 'GDEX']
_pg = {m: (ja, en) for ja, en, ms in PAYGRP for m in ms}
_unknown_pay = set()


def paygroup(o):
    m = (o['pay_method'] or '').strip()
    if m in _pg:
        return _pg[m]
    if m and m not in PAYOTHER_OK:
        _unknown_pay.add(m)
    return PAYOTHER


paym = []
for ja, en in [(g[0], g[1]) for g in PAYGRP] + [PAYOTHER]:
    gs = [o for o in sales if paygroup(o)[0] == ja]
    if not gs:
        continue
    sub = grp(gs, lambda o: (o['pay_method'] or '').strip() or u'(未記録)')
    paym.append(dict(name=ja, en=en, rev=R2(sum(o['total'] for o in gs)), orders=len(gs),
                     units=sum(o['units'] for o in gs), items=sub))
paym.sort(key=lambda x: -x['rev'])
if _unknown_pay:
    print(u'!! PAYGRP に無い決済方法(「その他」に入っています):', sorted(_unknown_pay))
WD = [u'月', u'火', u'水', u'木', u'金', u'土', u'日']
dow = [dict(name=WD[i], rev=0.0, orders=0, units=0, retail_rev=0.0, retail_orders=0, retail_units=0,
                off=0.0, off_orders=0, off_units=0)
       for i in range(7)]
for o in sales:
    i = datetime.date(*map(int, o['date'].split('-'))).weekday()
    dow[i]['rev'] = R2(dow[i]['rev'] + o['total'])
    dow[i]['orders'] += 1
    dow[i]['units'] += o['units']
    if not iswh(o):
        dow[i]['retail_rev'] = R2(dow[i]['retail_rev'] + o['total'])
        dow[i]['retail_orders'] += 1
        dow[i]['retail_units'] += o['units']
    # 曜日・時間帯は JB 店の売れ方を見るためのもの。会場の伝票が混ざると
    # 会期の曜日だけ跳ね上がって店の傾向が読めなくなるので、イベントは外す
    # (2026-11-27 Keisuke)。
    if isoff(o) and not isev(o):
        dow[i]['off'] = R2(dow[i]['off'] + o['total'])
        dow[i]['off_orders'] += 1
        dow[i]['off_units'] += o['units']

hours = [dict(h=h, n=0, rev=0.0) for h in range(9, 22)]
hi = {h['h']: h for h in hours}
for o in sales:
    if not isoff(o) or isev(o):      # 曜日と同じく、会場の伝票は入れない
        continue
    hh = int(o['dt'][11:13])
    if hh in hi:
        hi[hh]['n'] += 1
        hi[hh]['rev'] = R2(hi[hh]['rev'] + o['total'])

basket = collections.Counter(o['units'] for o in sales)

unpaid_rows = [dict(dt=o['dt'], invoice=o['invoice'], channel=o['channel'], status=o['status'],
                    total=R2(o['total']), units=o['units'], items=items_str(o))
               for o in sorted(unpaid, key=lambda x: x['dt'])]
lost_rows = [dict(dt=o['dt'], invoice=o['invoice'], channel=o['channel'], status=o['status'],
                  pay=o['pay'], total=R2(o['total']), units=o['units'], items=items_str(o))
             for o in sorted(lost, key=lambda x: x['dt'])]
sales_rows = [dict(dt=o['dt'], invoice=o['invoice'], channel=o['channel'], seg=o['seg'],
                   status=o['status'], total=R2(o['total']), units=o['units'], state=o['state'],
                   pay_method=o['pay_method'], region=region(o), region_en=region_en(o),
                   items=items_str(o, skip_fee=True))
              for o in sorted(sales, key=lambda x: x['dt'])]

# 明細は1本にまとめ、画面側でプルダウン絞り込みする
KIND = {'sales': u'売上', 'cancelled': u'キャンセル', 'returned': u'返品', 'pending': u'処理中'}
all_rows = [dict(dt=o['dt'], invoice=o['invoice'] or u'—', channel=o['channel'], seg=o['seg'],
                 status=o['status'], pay=o['pay'], kind=KIND.get(o['bucket'], o['bucket']),
                 bucket=o['bucket'], total=R2(o['total']), units=o['units'],
                 shoe_units=o['shoe_units'], vff_units=o['vff_units'], state=o['state'],
                 lines=o['n_lines'], pay_method=o['pay_method'],
                 region=region(o), region_en=region_en(o),
                 items=items_str(o, skip_fee=True))
            for o in sorted(O, key=lambda x: x['dt'])]

off = [o for o in sales if isoff(o)]
on = [o for o in sales if ison(o)]
wh = [o for o in sales if iswh(o)]
loff = [o for o in lost if o['channel'] == CH_POS]
lon = [o for o in lost if o['channel'] != CH_POS]

# --- 在庫 -------------------------------------------------------------
# build_stock.py は「在庫エクスポート時点の土台」だけを持っている。
# 販売は毎週更新されるが在庫エクスポートは毎回もらえるとは限らないので、
# 基準日より後に売れた分をここで引く。販売だけ更新しても在庫がその分減る。
STOCK_WEEKS = 4            # 「直近」の窓


def _nsz(x):
    return (x or '').replace('cm', '').replace('CM', '').strip()


try:
    STOCK = json.load(open('stock.json', encoding='utf-8'))
except (IOError, OSError, ValueError):
    STOCK = None

if STOCK:
    _sm = STOCK['meta']
    # 在庫の基準は日付ではなく「エクスポートした時刻」。KL の会場販売のように
    # 同じ日の中でエクスポート前後に売れたものを取り違えないため。
    _asof = _sm['asof']
    _asof_ts = _sm.get('asof_ts') or (_asof + ' 23:59')
    _dmax = max(o['date'] for o in sales)
    _d0 = min(o['date'] for o in sales)
    _months = max(1.0, (datetime.date(*map(int, _dmax.split('-')))
                        - datetime.date(*map(int, _d0.split('-')))).days / 30.44)
    _cut = (datetime.date(*map(int, _dmax.split('-')))
            - datetime.timedelta(days=7 * STOCK_WEEKS)).isoformat()
    # SKU ではなく モデル×カラー×サイズ で結ぶ。Marugo は注文エクスポートが
    # Marugo Tab-2119、在庫が MTB0001(DN,24) と型番体系が違うため。
    _all, _rec, _aft, _lastsold = (collections.Counter(), collections.Counter(),
                                   collections.Counter(), {})
    for _o in sales:
        for _it in _o['items']:
            if _it['cat'] not in ('shoes', 'socks'):
                continue
            _k = (_it['model'], _it['color'] or u'(色の記録なし)',
                  _nsz(_it['size']) or u'(サイズなし)')
            _all[_k] += _it['qty']
            if _o['date'] > _cut:
                _rec[_k] += _it['qty']
            if (_o.get('dt') or _o['date']) > _asof_ts:   # 在庫エクスポートより後に売れた分
                _aft[_k] += _it['qty']
            if _k not in _lastsold or _o['date'] > _lastsold[_k]:
                _lastsold[_k] = _o['date']

    _neg = []
    for _i in STOCK['items']:
        _k = (_i['model'], _i['color'], _nsz(_i['size']))
        _a = _aft.get(_k, 0)
        _i['sold_after'] = _a
        _i['base'] = _i['sellable']
        if _i['sellable'] - _a < 0:
            _neg.append((_i['sku'], _i['sellable'], _a))
        _i['sellable'] = max(0, _i['sellable'] - _a)
        _i['onhand'] = max(0, _i['onhand'] - _a)
        _i['sold_all'] = _all.get(_k, 0)
        _i['sold_recent'] = _rec.get(_k, 0)
        _i['per_month'] = round(_all.get(_k, 0) / _months, 2)
        _i['last_sold'] = _lastsold.get(_k)
    # KL ポップアップに持ち出した分。総在庫の内訳なので引かずに別の列として持つ
    # (ダッシュボード側で JB = 総在庫 - 残す数 を出す)。
    try:
        _kl = json.load(open('kl_stock.json', encoding='utf-8'))
    except (IOError, OSError, ValueError):
        _kl = None
    if _kl:
        _klq = {(i['model'], i['color'], _nsz(i['size'])): i['qty'] for i in _kl['items']}
        _klbad = []
        for _i in STOCK['items']:
            _k = (_i['model'], _i['color'], _nsz(_i['size']))
            _i['kl'] = _klq.pop(_k, 0)
            if _i['kl'] > _i['sellable']:
                # 在庫エクスポート後に売れて総在庫が KL 持ち出しを下回った。
                # その SKU は KL にしか無かったということなので KL を減らす。
                _klbad.append((_i['sku'], _i['kl'], _i['sellable']))
                _i['kl'] = _i['sellable']
        # 会場で売れた分の手入力。注文エクスポートに同じ販売が出てきたら
        # 二重に引かないよう、その日以降の実績で足りている行は自動で止める。
        _byk = {(i['model'], i['color'], _nsz(i['size'])): i for i in STOCK['items']}
        _ksold, _kskip = 0, []
        for _s in _kl.get('sold', []):
            _k = (_s['model'], _s['color'], _nsz(_s['size']))
            _it = _byk.get(_k)
            if _it is None:
                print(u'!! KL販売: 在庫表に無い組み合わせ %s %s %s' % _k)
                continue
            _already = sum(_i2['qty'] for _o in sales if _o['date'] >= _s['date']
                           for _i2 in _o['items']
                           if (_i2['model'], _i2['color'] or u'(色の記録なし)',
                               _nsz(_i2['size'])) == _k)
            if _already >= _s['qty']:
                _kskip.append(u'%s %s %s' % _k)
                continue
            _it['kl'] = max(0, _it['kl'] - _s['qty'])
            _it['sellable'] = max(0, _it['sellable'] - _s['qty'])
            _it['onhand'] = max(0, _it['onhand'] - _s['qty'])
            _it['kl_sold'] = _it.get('kl_sold', 0) + _s['qty']
            _ksold += _s['qty']
        if _ksold:
            print(u'在庫: KL会場で売れた %d足 を手入力で差し引きました(JB には戻していません)' % _ksold)
        if _kskip:
            print(u'在庫: 販売実績に出てきたので手入力を止めた行: ' + u' / '.join(_kskip))

        _sm.update(kl_src=_kl['meta']['src'], kl_sold=_ksold, kl_sold_auto=_kskip,
                   kl_total=sum(i.get('kl', 0) for i in STOCK['items']))
        print(u'在庫: うち KL 持ち出し %d足 (%s)' % (_sm['kl_total'], _sm['kl_src']))
        if _klq:
            print(u'!! KL 側にあって在庫表に無い組み合わせ: '
                  + u' / '.join(u'%s %s %s' % k for k in sorted(_klq)))
        for _sk, _q, _s in _klbad:
            print(u'在庫: KL 持ち出しを総在庫に合わせました: %s KL%d -> %d' % (_sk, _q, _s))
    else:
        for _i in STOCK['items']:
            _i['kl'] = 0

    _have = {(i['model'], i['color'], _nsz(i['size'])) for i in STOCK['items']}
    _sm.update(weeks=STOCK_WEEKS, months=round(_months, 2), since=_d0,
               sales_until=_dmax, deducted=sum(_aft.values()),
               unmatched_sku=sorted(u'%s / %s / %s' % k for k in _all if k not in _have))
    print(u'在庫: 基準 %s の %d足 から、それ以降の販売 %d足 を引いて %d足 (販売実績は %s まで)'
          % (_asof_ts, sum(i['base'] for i in STOCK['items']), sum(_aft.values()),
             sum(i['sellable'] for i in STOCK['items']), _dmax))
    if _neg:
        print(u'!! 引きすぎてマイナスになる SKU があります。0 に丸めました。在庫を再エクスポートしてください:')
        for _sk, _b, _a in _neg:
            print(u'   %s  基準%d - 販売%d' % (_sk, _b, _a))


# --- イベント(ポップアップ) ------------------------------------------
# 会期中は店にスタッフが居らず、オンライン以外の伝票は全部会場のもの
# (2026-11-16 Keisuke)。SiteGiant には会場を示す欄が無いので、
# 「この日付のオフライン伝票」でしか切り出せない。会場と店を同じ日に
# 動かした時はこの定義では分けられないので、その時は別の手を考えること。
def event_block(ev):
    _ex = set(ev.get('exclude') or [])
    es = [o for o in sales if ev['start'] <= o['date'] <= ev['end'] and isoff(o)
          and o['order_id'] not in _ex]
    days = []
    _d = datetime.date(*map(int, ev['start'].split('-')))
    _end = datetime.date(*map(int, ev['end'].split('-')))
    while _d <= _end:
        _k = _d.isoformat()
        x = [o for o in es if o['date'] == _k]
        days.append(dict(date=_k, dow=WD[_d.weekday()], rev=R2(sum(o['total'] for o in x)),
                         orders=len(x), units=sum(o['units'] for o in x),
                         shoe_units=sum(o['shoe_units'] for o in x),
                         sock_units=sum(o['units'] - o['shoe_units'] for o in x)))
        _d += datetime.timedelta(days=1)

    # 商品の内訳。モデル単位と、カラー・サイズまで割った明細の2本立て
    bym, byv = {}, {}
    for o in es:
        for it in o['items']:
            if it['cat'] not in ('shoes', 'socks'):
                continue
            m = bym.setdefault((it['cat'], it['model']), dict(cat=it['cat'], model=it['model'],
                                                              units=0, rev=0.0))
            m['units'] += it['qty']; m['rev'] += it['total']
            k = (it['cat'], it['model'], it['color'] or u'-', it['size'] or u'-')
            v = byv.setdefault(k, dict(cat=it['cat'], model=it['model'], color=k[2], size=k[3],
                                       units=0, rev=0.0))
            v['units'] += it['qty']; v['rev'] += it['total']
    for d in list(bym.values()) + list(byv.values()):
        d['rev'] = R2(d['rev'])

    # 比較の物差し。会期と同じ曜日・同じ日数を、会期前の4週分で平均する
    _ws = set(datetime.date(*map(int, d['date'].split('-'))).weekday() for d in days)
    _base = [o for o in sales if isoff(o) and o['date'] < ev['start']
             and datetime.date(*map(int, o['date'].split('-'))).weekday() in _ws
             and o['date'] >= (datetime.date(*map(int, ev['start'].split('-')))
                               - datetime.timedelta(days=28)).isoformat()]
    # 分母は「売れた日」ではなく営業日。売上ゼロの日を外すと平均が実態より高く出る
    _bd, _dd = 0, (datetime.date(*map(int, ev['start'].split('-')))
                   - datetime.timedelta(days=28))
    while _dd < datetime.date(*map(int, ev['start'].split('-'))):
        if _dd.weekday() in _ws and _dd.isoformat() not in closed_days:
            _bd += 1
        _dd += datetime.timedelta(days=1)
    base = dict(days=_bd, rev=R2(sum(o['total'] for o in _base)), orders=len(_base),
                units=sum(o['units'] for o in _base),
                per_day=R2(sum(o['total'] for o in _base) / _bd) if _bd else None)

    rev = R2(sum(o['total'] for o in es))
    units = sum(o['units'] for o in es)
    return dict(ev, days=days, rev=rev, orders=len(es), units=units,
                shoe_units=sum(o['shoe_units'] for o in es),
                sock_units=units - sum(o['shoe_units'] for o in es),
                aov=R2(rev / len(es)) if es else 0,
                upo=round(units / len(es), 2) if es else 0,
                models=sorted(bym.values(), key=lambda x: (x['cat'] != 'shoes', -x['units'], x['model'])),
                variants=sorted(byv.values(), key=lambda x: (x['cat'] != 'shoes', x['model'],
                                                             x['color'], x['size'])),
                base=base)


events = sorted((event_block(e) for e in EVENTS), key=lambda e: e['start'])
for _e in events:
    print(u'イベント %s: RM%s / %d伝票 / %d点 (シューズ%d・ソックス%d)'
          % (_e['label'], '{:,.2f}'.format(_e['rev']), _e['orders'], _e['units'],
             _e['shoe_units'], _e['sock_units']))

P = dict(
    stock=STOCK, events=events,
    meta=dict(source=J['meta'].get('src') or J['meta'].get('source'), asof=ASOF,
              period=[d0.isoformat(), d1.isoformat()], days=days,
              lines=J['meta']['rows'], n_orders_raw=J['meta']['n_orders'], n_orders=len(O)),
    kpi=dict(total=block(sales), offline=block(off), online=block(on), wholesale=block(wh),
             lost=block(lost), cancelled=block(canc), returned=block(retn),
             unpaid=block(unpaid), lost_offline=block(loff), lost_online=block(lon),
             active_days=len([d for d in daily if d['off'] + d['on'] > 0])),
    daily=daily, weekly=weekly, monthly=monthly, closed_days=closed_days, channels=chan, channels_by_month=channels_by_month, models=models,
    models_by_month=models_by_month, sizes=sizes, colors=colors,
    states=states, regions=regions, regions_by_month=regions_by_month, regions_sets=regions_sets, regions_meta=regions_meta, payments=paym, dow=dow, hours=hours,
    basket=[dict(n=k, orders=v) for k, v in sorted(basket.items())],
    unpaid_rows=unpaid_rows, lost_rows=lost_rows, sales_rows=sales_rows, all_rows=all_rows,
)
OUTF = 'payload_retail.json' if EXCL_WH else 'payload.json'
open(OUTF, 'w', encoding='utf-8').write(json.dumps(P, ensure_ascii=False, separators=(',', ':')))
print(OUTF, 'written', len(json.dumps(P, ensure_ascii=False)), 'chars')
print(json.dumps(P['kpi'], ensure_ascii=False, indent=1))
print('weekly:', json.dumps(P['weekly'], ensure_ascii=False, indent=1))
print('monthly:', json.dumps(P['monthly'], ensure_ascii=False, indent=1))
print('channels:', json.dumps(P['channels'], ensure_ascii=False, indent=1))

# 通常版を書いたら、続けて卸売を除いた版も作る
if not EXCL_WH:
    subprocess.run([sys.executable, os.path.abspath(__file__)],
                   env=dict(os.environ, EXCLUDE_WH='1'), check=True, stdout=subprocess.DEVNULL)
    print('payload_retail.json written')
