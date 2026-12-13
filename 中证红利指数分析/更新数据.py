# -*- coding: utf-8 -*-
"""
红利/行业指数十年对数趋势观测 · 数据生成脚本
==========================================
从中证指数有限公司官网日线行情接口抓取多只指数的「价格指数」与「全收益指数」
过去十年日线收盘，并抓取跟踪各指数的相关产品（ETF/指数基金），生成
index.html 所读取的 data.js。

数据源: https://www.csindex.com.cn/csindex-home/perf/index-perf
        https://www.csindex.com.cn/csindex-home/index-list/queryByIndexCode/{code}
输出:   data.js  (window.TREND_DATA = {...})
缓存:   data_cache/<code>.csv  (当日生成则复用，避免触发官网限流)
"""
import os
import io
import json
import time
import datetime

import requests
import pandas as pd

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_JS = os.path.join(BASE_DIR, 'data.js')
CACHE_DIR = os.path.join(BASE_DIR, 'data_cache')
os.makedirs(CACHE_DIR, exist_ok=True)

# 数据起点：2016 年首个交易日附近（与原页面保持一致的"十年"口径）
START_DATE = '20160104'
END_DATE = datetime.date.today().strftime('%Y%m%d')

# 指数清单：group=dividend 红利类 / industry 行业类；侧边栏顺序与此一致
INDEX_LIST = [
    {'key': 'dividend',    'name': '中证红利',         'price': '000922',      'total': 'H00922',       'group': 'dividend'},
    {'key': 'sse_div',     'name': '上证红利',         'price': '000015',      'total': 'H00015',       'group': 'dividend'},
    {'key': 'div_lv',      'name': '中证红利低波动',    'price': 'H30269',     'total': 'H20269',       'group': 'dividend'},
    {'key': 'div_lv100',   'name': '中证红利低波动100', 'price': '930955',     'total': 'H20955',       'group': 'dividend'},
    {'key': 'soe_div50',   'name': '中证央企红利50',    'price': '931231',     'total': '931231CNY01',  'group': 'dividend'},
    {'key': 'div_quality', 'name': '中证全指红利质量',   'price': '932315',     'total': '932315CNY010', 'group': 'dividend'},
    {'key': 'csi300_div',  'name': '沪深300红利',      'price': '000821',      'total': 'H00821',       'group': 'dividend'},
    {'key': 'shs_div_lv',  'name': '沪港深红利成长低波', 'price': '931157',      'total': 'H21157',       'group': 'dividend'},
    {'key': 'bank',        'name': '中证银行',         'price': '399986',      'total': 'H20180',       'group': 'industry'},
    {'key': 'coal',        'name': '中证煤炭',         'price': '399998',      'total': 'H20596',       'group': 'industry'},
    {'key': 'oilgas',      'name': '中证油气产业',      'price': 'H30198',     'total': 'H20198',       'group': 'industry'},
]

SESSION = requests.Session()
SESSION.headers.update({
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
    'Referer': 'https://www.csindex.com.cn/',
})


def _display_code(code):
    """中证官网代码 -> 页面展示代码（000 上证、399 深证、其余 CSI）。"""
    if code.startswith('000'):
        return code + '.SH'
    if code.startswith('399'):
        return code + '.SZ'
    return code + '.CSI'


def _norm_date(val):
    s = str(val)
    if len(s) == 8 and s.isdigit():
        return f'{s[:4]}-{s[4:6]}-{s[6:8]}'
    return s


def _fetch_raw(code, start, end, tries=8):
    """带退避重试地抓取中证官网行情 JSON，失败后回退 akshare 同源接口。"""
    last_err = None
    for i in range(tries):
        try:
            r = SESSION.get(
                'https://www.csindex.com.cn/csindex-home/perf/index-perf',
                params={'indexCode': code, 'startDate': start, 'endDate': end},
                timeout=45,
            )
            if r.status_code == 200 and r.text.strip():
                try:
                    j = r.json()
                except Exception as e:
                    last_err = 'json %s: %r' % (e, r.text[:80])
                else:
                    data = j.get('data')
                    if isinstance(data, list):
                        return data
                    last_err = 'no data: %s' % str(j)[:80]
            else:
                last_err = 'http %s: %r' % (r.status_code, r.text[:60])
        except Exception as e:
            last_err = repr(e)
        time.sleep(3 + i * 3)
    # 回退：akshare 同源接口（内部同样请求中证官网，带自身重试）
    try:
        import akshare as ak
        df = ak.stock_zh_index_hist_csindex(symbol=code, start_date=start, end_date=end)
        if df is not None and not df.empty:
            print('    [回退 akshare] %s 取得 %d 行' % (code, len(df)))
            return df.to_dict('records')
        last_err = 'akshare 返回空'
    except Exception as e:
        last_err = 'akshare fallback failed: %s' % e
    raise RuntimeError('抓取失败 %s: %s' % (code, last_err))


def _row_name(row):
    return row.get('指数中文全称') or row.get('indexNameCnAll') or ''


def fetch_series(code, start=START_DATE, end=END_DATE):
    """返回 (series[[date,close]], full_name)；带本地 CSV 缓存。"""
    cache_path = os.path.join(CACHE_DIR, f'{code}.csv')
    today = datetime.date.today()
    need_day = today
    # 缓存命中条件：文件存在、尾部日期已到最近交易日或文件为今天生成
    if os.path.exists(cache_path):
        try:
            cached = pd.read_csv(cache_path)
            mtime = datetime.date.fromtimestamp(os.path.getmtime(cache_path))
            last_dt = pd.to_datetime(cached['date']).max().date()
            if (not cached.empty) and (mtime == today or last_dt >= need_day - datetime.timedelta(days=3)):
                series = [[r['date'], float(r['close'])] for _, r in cached.iterrows()]
                return series, str(cached['name'].iloc[0]) if 'name' in cached.columns else code
        except Exception:
            pass  # 缓存损坏则重抓

    data = _fetch_raw(code, start, end)
    series = []
    full_name = ''
    for row in data:
        d = _norm_date(row.get('日期') or row.get('tradeDate'))
        c = row.get('收盘')
        if c is None:
            c = row.get('close')
        if not full_name:
            full_name = _row_name(row)
        try:
            cv = float(c)
        except (TypeError, ValueError):
            continue
        if not (cv > 0):
            continue
        if not d or len(d) < 8:
            continue
        series.append([d, cv])
    # 按日期升序、去重（取同日最后一条）
    series.sort(key=lambda x: x[0])
    dedup = {}
    for d, c in series:
        dedup[d] = c
    series = [[d, dedup[d]] for d in sorted(dedup)]

    if series:
        df = pd.DataFrame(series, columns=['date', 'close'])
        df['name'] = full_name or code
        df.to_csv(cache_path, index=False, encoding='utf-8-sig')
    return series, full_name or code


def build_compare(price_series, total_series):
    """对齐价格与全收益序列，以首日为 100 归一化，生成 compare 数组。"""
    pdict = {d: c for d, c in price_series}
    tdict = {d: c for d, c in total_series}
    common = sorted(set(pdict) & set(tdict))
    if not common:
        return []
    p0, t0 = pdict[common[0]], tdict[common[0]]
    return [[d, round(pdict[d] / p0 * 100, 4), round(tdict[d] / t0 * 100, 4)] for d in common]


def fetch_funds(code, tries=6):
    """抓取跟踪该指数的相关产品（ETF/指数基金等），返回简化列表，ETF 排在前面。"""
    last = None
    for i in range(tries):
        try:
            r = SESSION.get(
                f'https://www.csindex.com.cn/csindex-home/index-list/queryByIndexCode/{code}',
                params={'indexCode': code}, timeout=30)
            if r.status_code == 200 and r.text.strip().startswith(('[', '{')):
                j = r.json()
                items = j.get('data') if isinstance(j, dict) else j
                if isinstance(items, list):
                    funds = []
                    for it in items:
                        aum = it.get('aum')
                        try:
                            aum = float(aum)
                        except (TypeError, ValueError):
                            aum = None
                        funds.append({
                            'code': it.get('productCode') or '',
                            'name': it.get('fundName') or '',
                            'type': it.get('fundType') or '',
                            'aum': aum,
                        })
                    funds.sort(key=lambda f: 0 if f['type'] == 'ETF' else 1)
                    return funds
        except Exception as e:
            last = repr(e)
        time.sleep(2 + i * 2)
    print(f'    [相关产品] {code} 抓取失败: {last}')
    return []


def main():
    root = {
        'updated': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
        'source': '中证指数有限公司官网（日线收盘）',
        'list': [
            {'key': it['key'], 'name': it['name'], 'group': it['group'],
             'priceCode': it['price'], 'totalCode': it['total']}
            for it in INDEX_LIST
        ],
        'indices': {},
    }
    for it in INDEX_LIST:
        key, short = it['key'], it['name']
        print(f'[{short}] 抓取价格指数 {it["price"]} ...')
        price_series, price_name = fetch_series(it['price'])
        time.sleep(1.0)
        print(f'[{short}] 抓取全收益指数 {it["total"]} ...')
        total_series, total_name = fetch_series(it['total'])
        time.sleep(1.0)

        print(f'[{short}] 抓取相关产品(ETF) ...')
        funds = fetch_funds(it['price'])
        time.sleep(1.0)

        root['indices'][key] = {
            'name': short,
            'price': {
                'key': 'price', 'name': price_name, 'label': '价格指数',
                'code': _display_code(it['price']), 'note': '不含分红再投资',
                'series': price_series,
            },
            'total': {
                'key': 'total', 'name': total_name, 'label': '全收益指数',
                'code': _display_code(it['total']), 'note': '分红再投资',
                'series': total_series,
            },
            'compare': build_compare(price_series, total_series),
            'funds': funds,
        }
        etf_n = sum(1 for f in funds if f['type'] == 'ETF')
        print(f'  -> 价格 {len(price_series)} 条 / 全收益 {len(total_series)} 条 / 对齐 {len(root["indices"][key]["compare"])} 条 / 产品 {len(funds)} 只(ETF {etf_n})')

    payload = 'window.TREND_DATA = ' + json.dumps(root, ensure_ascii=False, separators=(',', ':')) + ';'
    tmp = DATA_JS + '.tmp'
    with io.open(tmp, 'w', encoding='utf-8') as f:
        f.write('/* 红利/行业指数 · 价格指数与全收益指数十年数据及跟踪ETF（自动生成，请勿手工修改） */\n')
        f.write(payload)
        f.write('\n')
    os.replace(tmp, DATA_JS)
    print(f'\n已写入 {DATA_JS}  （{os.path.getsize(DATA_JS)} bytes）')
    print(f'数据更新时间: {root["updated"]}  截止日期: {END_DATE}')


if __name__ == '__main__':
    main()
