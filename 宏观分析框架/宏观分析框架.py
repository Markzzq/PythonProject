# -*- coding: utf-8 -*-
"""
宏观分析框架 · 数据抓取与更新（日频）

主函数 main(): 抓取宏观日频数据 -> 写入 macro_cache.json 与 macro_data.js
页面 宏观分析框架.html 通过 <script src="macro_data.js"> 读取最新数据

抓取内容:
  1. 中国国债收益率: 3月 / 10年 / 30年（中国债券信息网收益率曲线）
  2. 美国国债收益率: 2月 / 10年 / 30年（新浪财经）
  3. 中美利率对比: 中美 10Y 收益率 + 利差
  4. 国际金价: COMEX 黄金（美元/盎司）
  5. 黄金股 ETF: 517520 单位净值 + 收盘价

数据区间: 2023-01-01 至今，全部为日频数据，建议每日收盘后执行一次。

数据源（均为 akshare / 东财同源接口）:
  中债      akshare.bond_china_yield
  美债      akshare.bond_gb_us_sina
  国际金价  akshare.futures_foreign_hist("GC")
  ETF 净值  天天基金 pingzhongdata（与 akshare.fund_etf_fund_info_em 同源）
  ETF 价格  akshare.fund_etf_hist_sina

用法:  python 宏观分析框架.py
       python 宏观分析框架.py --open
"""
import os
import re
import sys
import json
import time
import bisect
import webbrowser
from datetime import datetime

import akshare as ak
import pandas as pd
import requests
from io import StringIO

# ------------------------------------------------------------------ 配置
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HTML_PATH = os.path.join(BASE_DIR, '宏观分析框架.html')
CACHE_PATH = os.path.join(BASE_DIR, 'macro_cache.json')   # 原始数据缓存，保存在本文件夹
JS_PATH = os.path.join(BASE_DIR, 'macro_data.js')         # 页面直接读取的数据文件

START_DATE = '2023-01-01'        # 数据起始日期（近三年）
START_DATE_COMPACT = '20230101'
CN_CURVE_NAME = '中债国债收益率曲线'

ETF_CODE = '517520'              # 黄金股 ETF: 永赢中证沪深港黄金产业股票ETF
GOLD_SYMBOL = 'GC'               # 新浪外盘期货: COMEX 黄金
# A 股资金流向页跟踪的行业 ETF: (新浪代码, 展示名称)
# 债券 ETF: 中国十年国债 ETF / 美国 7-10 年国债 ETF
CN_BOND_ETF = ('sh511260', '十年国债ETF')
US_BOND_ETF_SYMBOL = 'IEF'
US_BOND_ETF_NAME = 'IEF 7-10年美债ETF'
NONFERROUS_ETF = ('sh512400', '有色金属ETF')   # 黄金页：联邦基金利率 vs 有色 ETF

ASHARE_ETFS = [
    ('sh588020', '科创成长ETF'),
    ('sh515880', '通信ETF'),
    ('sh588790', '科创AI ETF'),
    ('sz159206', '卫星ETF'),
    ('sz159915', '创业板ETF'),
    ('sz159755', '电池ETF'),
    ('sh588710', '科创半导体设备ETF'),
    ('sh515170', '食品饮料ETF'),
    ('sh516020', '化工ETF'),
    ('sh512800', '银行ETF'),
    ('sh512880', '证券ETF'),
    ('sz159770', '机器人ETF'),
    ('sz159611', '电力ETF'),
    ('sh515220', '煤炭ETF'),
]

# 美债期限 -> (新浪品种, 输出字段)
US_BOND_SYMBOLS = [
    ('美国2月期国债', 'm2'),
    ('美国3月期国债', 'm3'),
    ('美国2年期国债', 'y2'),
    ('美国10年期国债', 'y10'),
    ('美国30年期国债', 'y30'),
]

SCHEMA_VERSION = 4


# ------------------------------------------------------------------ 基础工具
def retry(func, attempts=3, wait=2):
    """失败重试，应对数据源偶发断连。"""
    last_err = None
    for i in range(attempts):
        try:
            return func()
        except Exception as e:  # noqa: BLE001
            last_err = e
            if i < attempts - 1:
                time.sleep(wait * (i + 1))
    raise last_err


def last_valid(df, col):
    """取某列最新的有效值。"""
    s = df[['date', col]].dropna()
    if s.empty:
        return None
    row = s.iloc[-1]
    return {'value': round(float(row[col]), 4), 'date': row['date']}


def series(df, col):
    """把 DataFrame 列转成 JSON 安全的数组（NaN -> None）。"""
    return [None if pd.isna(v) else round(float(v), 4) for v in df[col]]


# ------------------------------------------------------------------ 中债
def fetch_cn_yield():
    """中国国债收益率曲线: 3月 / 1年 / 10年 / 30年，日频。"""
    current_year = datetime.now().year
    today = datetime.now().strftime('%Y%m%d')
    frames = []

    # 接口单次查询跨度需小于一年，按年分段抓取
    for year in range(2023, current_year + 1):
        start = '%d0101' % year
        end = today if year == current_year else '%d1231' % year
        df = retry(lambda s=start, e=end: ak.bond_china_yield(start_date=s, end_date=e))
        df = df[df['曲线名称'] == CN_CURVE_NAME]
        if df.empty:
            continue
        frames.append(df[['日期', '3月', '1年', '10年', '30年']])

    if not frames:
        raise ValueError('未获取到中债国债收益率曲线')

    df = pd.concat(frames, ignore_index=True)
    df = df.rename(columns={
        '日期': 'date', '3月': 'cn3m', '1年': 'cn1', '10年': 'cn10', '30年': 'cn30',
    })
    df['date'] = pd.to_datetime(df['date'], errors='coerce').dt.strftime('%Y-%m-%d')
    for col in ('cn3m', 'cn1', 'cn10', 'cn30'):
        df[col] = pd.to_numeric(df[col], errors='coerce')
    df = df.dropna(subset=['date']).drop_duplicates('date').sort_values('date')
    df = df[df['date'] >= START_DATE].reset_index(drop=True)

    return df


# ------------------------------------------------------------------ 美债
def fetch_us_yield():
    """美国国债收益率: 2月 / 10年 / 30年，日频。"""
    merged = None
    for symbol, key in US_BOND_SYMBOLS:
        df = retry(lambda s=symbol: ak.bond_gb_us_sina(symbol=s))
        df = df[['date', 'close']].rename(columns={'close': key})
        df['date'] = pd.to_datetime(df['date'], errors='coerce').dt.strftime('%Y-%m-%d')
        df[key] = pd.to_numeric(df[key], errors='coerce')
        df = df.dropna(subset=['date']).drop_duplicates('date').sort_values('date')
        merged = df if merged is None else pd.merge(merged, df, on='date', how='outer')

    merged = merged.sort_values('date').reset_index(drop=True)
    return merged[merged['date'] >= START_DATE].reset_index(drop=True)


# ------------------------------------------------------------------ 中债 2Y
def fetch_cn_2y():
    """中国 2 年期国债收益率（中债收益率曲线不含 2Y，用 akshare 补）。"""
    df = retry(lambda: ak.bond_zh_us_rate(start_date=START_DATE_COMPACT))
    df = df.rename(columns={'日期': 'date', '中国国债收益率2年': 'cn2'})
    df = df[['date', 'cn2']].copy()
    df['date'] = pd.to_datetime(df['date'], errors='coerce').dt.strftime('%Y-%m-%d')
    df['cn2'] = pd.to_numeric(df['cn2'], errors='coerce')
    df = df.dropna(subset=['date']).drop_duplicates('date').sort_values('date')
    return df[df['date'] >= START_DATE].reset_index(drop=True)


# ------------------------------------------------------------------ 通胀预期（CPI 同比）
def fetch_cn_cpi():
    """中国 CPI 同比（东财经济数据，月度；按发布滞后 1 个月对齐）。"""
    url = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
    params = {
        'reportName': 'RPT_ECONOMY_CPI',
        'columns': 'ALL',
        'pageNumber': 1,
        'pageSize': 100,
        'sortColumns': 'REPORT_DATE',
        'sortTypes': -1,
    }
    resp = requests.get(url, params=params, headers={
        'User-Agent': 'Mozilla/5.0',
        'Referer': 'https://data.eastmoney.com/',
    }, timeout=20)
    resp.raise_for_status()
    data = (resp.json().get('result') or {}).get('data') or []

    rows = []
    for item in data:
        value = item.get('NATIONAL_SAME')
        ref = pd.to_datetime(item.get('REPORT_DATE'), errors='coerce')
        if value is None or pd.isna(ref):
            continue
        rows.append({
            'date': (ref + pd.DateOffset(months=1)).strftime('%Y-%m-%d'),
            'cpi': float(value),
            'period': item.get('TIME') or ref.strftime('%Y-%m'),
        })

    if not rows:
        raise ValueError('中国 CPI 数据为空')
    df = pd.DataFrame(rows).sort_values('date').reset_index(drop=True)
    return df[df['date'] >= START_DATE].reset_index(drop=True)


def fetch_us_cpi():
    """美国 CPI 同比（东财，月度；按实际发布日期对齐）。"""
    df = retry(lambda: ak.macro_usa_cpi_yoy()).copy()
    df = df.rename(columns={'时间': 'ref', '发布日期': 'pub', '现值': 'cpi'})
    df['cpi'] = pd.to_numeric(df['cpi'], errors='coerce')
    df['date'] = pd.to_datetime(df['pub'], errors='coerce').dt.strftime('%Y-%m-%d')
    df['period'] = pd.to_datetime(df['ref'], errors='coerce').dt.strftime('%Y-%m')
    df = df.dropna(subset=['date', 'cpi']).sort_values('date').reset_index(drop=True)
    if df.empty:
        raise ValueError('美国 CPI 数据为空')
    return df[['date', 'cpi', 'period']]


# ------------------------------------------------------------------ 美联储目标利率
def fetch_fed_target():
    """美联储目标利率上限（FRED DFEDTARU，日频）。"""
    resp = requests.get(
        'https://fred.stlouisfed.org/graph/fredgraph.csv?id=DFEDTARU',
        timeout=20,
    )
    resp.raise_for_status()
    df = pd.read_csv(StringIO(resp.text))
    df.columns = ['date', 'target']
    df['target'] = pd.to_numeric(df['target'], errors='coerce')
    df['date'] = pd.to_datetime(df['date'], errors='coerce').dt.strftime('%Y-%m-%d')
    df = df.dropna().drop_duplicates('date').sort_values('date')
    df = df[df['date'] >= START_DATE].reset_index(drop=True)
    if df.empty:
        raise ValueError('美联储目标利率数据为空')
    return df


# ------------------------------------------------------------------ 辅助
def try_sub(name, func):
    """附加数据源失败时降级为空，不影响主流程。"""
    try:
        return func()
    except Exception as e:  # noqa: BLE001
        print('[WARN] %s 抓取失败: %s' % (name, e))
        return None


def asof_merge(master, frame, value_col, out_col):
    """把低频/稀疏序列按日期向前对齐到日频主表。"""
    if frame is None or frame.empty:
        master[out_col] = float('nan')
        return master

    left = master.copy()
    left['_dt'] = pd.to_datetime(left['date'])
    right = frame[['date', value_col]].copy()
    right['_dt'] = pd.to_datetime(right['date'])
    right = right.dropna(subset=['_dt']).sort_values('_dt')[['_dt', value_col]]
    right = right.rename(columns={value_col: out_col})

    merged = pd.merge_asof(
        left.sort_values('_dt'), right, on='_dt', direction='backward',
    )
    merged = merged.drop(columns=['_dt']).sort_values('date').reset_index(drop=True)
    return merged


def spread_stat(master, col):
    """期限利差最新值、20 日变化与形态。"""
    s = master[['date', col]].dropna()
    if s.empty:
        return None
    last = float(s.iloc[-1][col])
    chg20 = float(last - s.iloc[-21][col]) if len(s) >= 21 else None
    if last < 0:
        state = '倒挂'
    elif chg20 is not None and chg20 > 0.05:
        state = '陡峭化'
    elif chg20 is not None and chg20 < -0.05:
        state = '平坦化'
    else:
        state = '震荡'
    return {
        'value': round(last, 4),
        'date': s.iloc[-1]['date'],
        'chg20': round(chg20, 4) if chg20 is not None else None,
        'state': state,
    }


# ------------------------------------------------------------------ 汇总债券
def fetch_bond():
    cn_df = fetch_cn_yield()

    # 中债 2Y 独立获取，失败时降级
    cn2_df = try_sub('中债2Y', fetch_cn_2y)
    if cn2_df is not None and not cn2_df.empty:
        cn_df = pd.merge(cn_df, cn2_df, on='date', how='outer').sort_values('date').reset_index(drop=True)
        cn_df['cn2'] = cn_df['cn2'].ffill()
    else:
        cn_df['cn2'] = float('nan')
    cn_df = cn_df[cn_df['date'] >= START_DATE].reset_index(drop=True)

    us_df = fetch_us_yield()

    # 日频主表: 中美交易日并集 + 向前填充
    all_cols = ['cn3m', 'cn1', 'cn2', 'cn10', 'cn30', 'm2', 'm3', 'y2', 'y10', 'y30']
    master = pd.merge(
        cn_df[['date', 'cn3m', 'cn1', 'cn2', 'cn10', 'cn30']],
        us_df[['date', 'm2', 'm3', 'y2', 'y10', 'y30']],
        on='date', how='outer',
    ).sort_values('date').reset_index(drop=True)
    master = master[master['date'] >= START_DATE].reset_index(drop=True)
    for col in all_cols:
        if col not in master.columns:
            master[col] = float('nan')
        master[col] = pd.to_numeric(master[col], errors='coerce')
    master[all_cols] = master[all_cols].ffill()

    # 期限利差
    master['cn_10_1'] = (master['cn10'] - master['cn1']).round(4)
    master['cn_10_2'] = (master['cn10'] - master['cn2']).round(4)
    master['us_10_2'] = (master['y10'] - master['y2']).round(4)
    master['us_10_3'] = (master['y10'] - master['m3']).round(4)

    # 远期利率: 中国 1Yx1Y、美国 2Yx8Y
    master['fwd_cn'] = (((1 + master['cn2'] / 100) ** 2 /
                         (1 + master['cn1'] / 100)) - 1) * 100
    master['fwd_us'] = ((((1 + master['y10'] / 100) ** 10 /
                          (1 + master['y2'] / 100) ** 2) ** (1 / 8)) - 1) * 100
    master['fwd_cn'] = master['fwd_cn'].round(4)
    master['fwd_us'] = master['fwd_us'].round(4)

    # 实际利率 = 10Y 名义收益率 - CPI 同比（作为通胀预期代理）
    cpi_cn = try_sub('中国CPI', fetch_cn_cpi)
    cpi_us = try_sub('美国CPI', fetch_us_cpi)
    fed = try_sub('美联储目标利率', fetch_fed_target)

    master = asof_merge(master, cpi_cn, 'cpi', 'cpi_cn')
    master = asof_merge(master, cpi_us, 'cpi', 'cpi_us')
    master = asof_merge(master, fed, 'target', 'fed_target')

    master['real_cn'] = (master['cn10'] - master['cpi_cn']).round(4)
    master['real_us'] = (master['y10'] - master['cpi_us']).round(4)

    # 短端隐含政策概率: 2M 美债相对目标利率，25bp/次
    master['policy_prob'] = (
        (master['m2'] - master['fed_target']) / 0.25 * 100
    ).clip(-100, 100).round(2)

    # 中美对比
    cmp = master[master['cn10'].notna() & master['y10'].notna()].copy()
    cmp['spread'] = (cmp['cn10'] - cmp['y10']).round(4)

    spread_10y, spread_date = None, None
    if not cmp.empty:
        spread_10y = round(float(cmp['spread'].iloc[-1]), 2)
        spread_date = cmp['date'].iloc[-1]

    # 实际利率最新值
    def real_stat(col, cpi_col):
        s = master[['date', col, cpi_col]].dropna(subset=[col])
        if s.empty:
            return None
        row = s.iloc[-1]
        return {
            'value': round(float(row[col]), 4),
            'date': row['date'],
            'cpi': None if pd.isna(row[cpi_col]) else round(float(row[cpi_col]), 2),
        }

    def last_period(frame):
        if frame is None or frame.empty:
            return None
        return frame.iloc[-1].get('period')

    real = {
        'cn': real_stat('real_cn', 'cpi_cn'),
        'us': real_stat('real_us', 'cpi_us'),
        'cpi_period_cn': last_period(cpi_cn),
        'cpi_period_us': last_period(cpi_us),
    }

    # 政策预期最新值
    policy = None
    s = master[['date', 'policy_prob', 'm2', 'fed_target']].dropna(subset=['policy_prob'])
    if not s.empty:
        row = s.iloc[-1]
        prob = float(row['policy_prob'])
        policy = {
            'date': row['date'],
            'prob': round(prob, 1),
            'direction': '加息' if prob >= 0 else '降息',
            'implied_bp': round((float(row['m2']) - float(row['fed_target'])) * 100, 1),
            'm2': round(float(row['m2']), 4),
            'target': round(float(row['fed_target']), 3),
        }

    return {
        'as_of': cn_df['date'].iloc[-1] if not cn_df.empty else None,
        'cn': {
            'y3m': last_valid(cn_df, 'cn3m'),
            'y1': last_valid(cn_df, 'cn1'),
            'y2': last_valid(cn_df, 'cn2'),
            'y10': last_valid(cn_df, 'cn10'),
            'y30': last_valid(cn_df, 'cn30'),
        },
        'us': {
            'm2': last_valid(us_df, 'm2'),
            'm3': last_valid(us_df, 'm3'),
            'y2': last_valid(us_df, 'y2'),
            'y10': last_valid(us_df, 'y10'),
            'y30': last_valid(us_df, 'y30'),
        },
        'spread_10y': spread_10y,
        'spread_date': spread_date,
        'spreads': {
            'cn_10_1': spread_stat(master, 'cn_10_1'),
            'cn_10_2': spread_stat(master, 'cn_10_2'),
            'us_10_2': spread_stat(master, 'us_10_2'),
            'us_10_3': spread_stat(master, 'us_10_3'),
        },
        'real': real,
        'forward': {
            'cn_1y1y': last_valid(master, 'fwd_cn'),
            'us_2y8y': last_valid(master, 'fwd_us'),
        },
        'policy': policy,
        'history': {
            'cn': {
                'dates': cn_df['date'].tolist(),
                'y3m': series(cn_df, 'cn3m'),
                'y1': series(cn_df, 'cn1'),
                'y2': series(cn_df, 'cn2'),
                'y10': series(cn_df, 'cn10'),
                'y30': series(cn_df, 'cn30'),
            },
            'us': {
                'dates': us_df['date'].tolist(),
                'm2': series(us_df, 'm2'),
                'm3': series(us_df, 'm3'),
                'y2': series(us_df, 'y2'),
                'y10': series(us_df, 'y10'),
                'y30': series(us_df, 'y30'),
            },
            'compare': {
                'dates': cmp['date'].tolist(),
                'cn10': series(cmp, 'cn10'),
                'us10': series(cmp, 'y10'),
                'spread': series(cmp, 'spread'),
            },
            'spreads': {
                'dates': master['date'].tolist(),
                'cn_10_1': series(master, 'cn_10_1'),
                'cn_10_2': series(master, 'cn_10_2'),
                'us_10_2': series(master, 'us_10_2'),
                'us_10_3': series(master, 'us_10_3'),
            },
            'real': {
                'dates': master['date'].tolist(),
                'cn': series(master, 'real_cn'),
                'us': series(master, 'real_us'),
            },
            'forward': {
                'dates': master['date'].tolist(),
                'cn_1y1y': series(master, 'fwd_cn'),
                'us_2y8y': series(master, 'fwd_us'),
                'policy_prob': series(master, 'policy_prob'),
            },
            'fed': {
                'dates': master['date'].tolist(),
                'target': series(master, 'fed_target'),
            },
        },
    }


# ------------------------------------------------------------------ ETF 价格（前复权）
def _normalize_price(df):
    df = df.copy()
    df['date'] = pd.to_datetime(df['date'], errors='coerce').dt.strftime('%Y-%m-%d')
    df['close'] = pd.to_numeric(df['close'], errors='coerce')
    return df.dropna(subset=['date', 'close']).drop_duplicates('date').sort_values('date')


def _apply_etf_qfq(df, symbol):
    """前复权：先消除份额折算跳空，再用累计分红消除除息跳空。"""
    # 1) 份额折算：单日涨跌超过 ±25% 视为份额折算，按比例回溯调整
    closes = df['close'].tolist()
    factor = 1.0
    adjusted = closes[:]
    for i in range(len(closes) - 1, 0, -1):
        prev, cur = closes[i - 1], closes[i]
        if prev and cur:
            ratio = cur / prev
            if ratio < 0.75 or ratio > 1.33:
                factor *= ratio
        if prev:
            adjusted[i - 1] = round(float(prev) * factor, 4)
    df = df.copy()
    df['close'] = adjusted

    # 2) 分红除息：按累计分红把历史价格平移，最新价保持不变
    try:
        div = ak.fund_etf_dividend_sina(symbol=symbol)
    except Exception:  # noqa: BLE001
        return df
    if div is None or div.empty:
        return df

    div = div.rename(columns={'日期': 'date', '累计分红': 'cum'})
    div['date'] = pd.to_datetime(div['date'], errors='coerce').dt.strftime('%Y-%m-%d')
    div['cum'] = pd.to_numeric(div['cum'], errors='coerce')
    div = div.dropna().drop_duplicates('date').sort_values('date')
    if div.empty:
        return df

    total = float(div['cum'].iloc[-1])
    if total <= 0:
        return df

    div_dates = div['date'].tolist()
    div_cums = div['cum'].tolist()
    out = df.copy()
    adjusted = []
    for date, close in zip(out['date'], out['close']):
        idx = bisect.bisect_right(div_dates, date) - 1
        cum_before = div_cums[idx] if idx >= 0 else 0.0
        adjusted.append(round(float(close) - (total - cum_before), 4))
    out['close'] = adjusted
    return out


def _etf_price_frame(df, symbol=None):
    df = _normalize_price(df)
    if symbol:
        df = _apply_etf_qfq(df, symbol)
    return df[df['date'] >= START_DATE].reset_index(drop=True)


def fetch_bond_etfs():
    """中国十年国债 ETF 与美国 7-10 年美债 ETF（IEF）价格走势（前复权）。"""
    cn_df = _etf_price_frame(
        retry(lambda: ak.fund_etf_hist_sina(symbol=CN_BOND_ETF[0])),
        CN_BOND_ETF[0],
    )
    us_df = _etf_price_frame(
        retry(lambda: ak.stock_us_daily(symbol=US_BOND_ETF_SYMBOL, adjust='qfq')),
    )

    def pack(frame, code, name):
        if frame.empty:
            return None
        return {
            'code': code,
            'name': name,
            'as_of': frame['date'].iloc[-1],
            'price': round(float(frame['close'].iloc[-1]), 3),
            'history': {
                'dates': frame['date'].tolist(),
                'close': [round(float(v), 3) for v in frame['close']],
            },
        }

    cn_item = pack(cn_df, CN_BOND_ETF[0][-6:], CN_BOND_ETF[1])
    us_item = pack(us_df, US_BOND_ETF_SYMBOL, US_BOND_ETF_NAME)
    dates = [x['as_of'] for x in (cn_item, us_item) if x]
    if not dates:
        raise ValueError('国债 ETF 数据为空')
    return {'as_of': max(dates), 'cn': cn_item, 'us': us_item}


# ------------------------------------------------------------------ 美元指数
def fetch_dollar_index():
    """美元指数 UDI：东财全球指数（secid=100.UDI），日频。"""
    resp = requests.get(
        'https://push2his.eastmoney.com/api/qt/stock/kline/get',
        params={
            'secid': '100.UDI', 'klt': '101', 'fqt': '0',
            'beg': START_DATE_COMPACT, 'end': '20261231', 'lmt': '1000000',
            'fields1': 'f1,f2,f3,f4,f5,f6',
            'fields2': 'f51,f52,f53,f54,f55,f56,f57,f58',
        },
        headers={'User-Agent': 'Mozilla/5.0', 'Referer': 'https://quote.eastmoney.com/'},
        timeout=20,
    )
    resp.raise_for_status()
    klines = ((resp.json().get('data') or {}).get('klines')) or []
    if not klines:
        raise ValueError('美元指数 UDI 数据为空')

    rows = []
    for line in klines:
        parts = line.split(',')
        if len(parts) < 3:
            continue
        rows.append({'date': parts[0], 'close': float(parts[2])})

    df = pd.DataFrame(rows)
    df['date'] = pd.to_datetime(df['date'], errors='coerce').dt.strftime('%Y-%m-%d')
    df['close'] = pd.to_numeric(df['close'], errors='coerce')
    df = df.dropna().drop_duplicates('date').sort_values('date')
    df = df[df['date'] >= START_DATE].reset_index(drop=True)
    if df.empty:
        raise ValueError('美元指数 UDI 数据为空')

    last = float(df['close'].iloc[-1])
    prev = float(df['close'].iloc[-2]) if len(df) > 1 else last
    return {
        'as_of': df['date'].iloc[-1],
        'price': round(last, 4),
        'chg_pct': round((last / prev - 1) * 100, 2) if prev else None,
        'history': {
            'dates': df['date'].tolist(),
            'close': [round(float(v), 4) for v in df['close']],
        },
    }


# ------------------------------------------------------------------ 黄金
def fetch_gold():
    """COMEX 黄金日线（美元/盎司），2023-01-01 起。"""
    df = retry(lambda: ak.futures_foreign_hist(symbol=GOLD_SYMBOL)).copy()
    df['date'] = pd.to_datetime(df['date'], errors='coerce').dt.strftime('%Y-%m-%d')
    df['close'] = pd.to_numeric(df['close'], errors='coerce')
    df = df.dropna(subset=['date', 'close']).drop_duplicates('date').sort_values('date')
    df = df[df['date'] >= START_DATE].reset_index(drop=True)
    if df.empty:
        raise ValueError('COMEX 黄金无数据')

    price = float(df['close'].iloc[-1])
    prev = float(df['close'].iloc[-2]) if len(df) > 1 else price
    chg_pct = (price / prev - 1) * 100 if prev else 0.0

    return {
        'as_of': df['date'].iloc[-1],
        'price': round(price, 2),
        'prev': round(prev, 2),
        'chg_pct': round(chg_pct, 2),
        'date': df['date'].iloc[-1],
        'history': {
            'dates': df['date'].tolist(),
            'close': [round(float(v), 2) for v in df['close']],
        },
    }


# ------------------------------------------------------------------ 黄金股 ETF
def _fetch_nav_pingzhong(code):
    """解析天天基金 pingzhongdata JS，获取日频单位净值（与 akshare 同源）。"""
    url = 'https://fund.eastmoney.com/pingzhongdata/%s.js' % code
    resp = requests.get(url, headers={
        'User-Agent': 'Mozilla/5.0',
        'Referer': 'https://fund.eastmoney.com/',
    }, timeout=20)
    resp.raise_for_status()

    match = re.search(r'Data_netWorthTrend\s*=\s*(\[.*?\]);', resp.text, re.S)
    if not match:
        raise ValueError('未找到 ETF 净值数据')

    records = json.loads(match.group(1))
    if not records:
        raise ValueError('ETF 净值数据为空')

    frame = pd.DataFrame(records)
    frame['date'] = (pd.to_datetime(frame['x'], unit='ms', utc=True)
                     .dt.tz_convert('Asia/Shanghai').dt.tz_localize(None)
                     .dt.strftime('%Y-%m-%d'))
    frame['nav'] = pd.to_numeric(frame['y'], errors='coerce')
    frame = frame[['date', 'nav']].dropna()
    frame = frame.drop_duplicates('date').sort_values('date')
    frame = frame[frame['date'] >= START_DATE].reset_index(drop=True)

    name_match = re.search(r'fS_name\s*=\s*"([^"]+)"', resp.text)
    name = name_match.group(1) if name_match else '黄金股ETF'
    return frame, name


def fetch_gold_etf():
    """黄金股 ETF: 日频单位净值 + 最新收盘价。"""
    nav_df, name = retry(lambda: _fetch_nav_pingzhong(ETF_CODE))
    if nav_df.empty:
        raise ValueError('ETF 净值区间内无数据')

    nav = float(nav_df['nav'].iloc[-1])
    nav_prev = float(nav_df['nav'].iloc[-2]) if len(nav_df) > 1 else nav
    nav_chg_pct = (nav / nav_prev - 1) * 100 if nav_prev else 0.0

    # 收盘价（新浪）：用于最新价格展示
    hist = retry(lambda: ak.fund_etf_hist_sina(symbol='sh' + ETF_CODE)).copy()
    hist['date'] = pd.to_datetime(hist['date'], errors='coerce').dt.strftime('%Y-%m-%d')
    hist['close'] = pd.to_numeric(hist['close'], errors='coerce')
    hist = hist.dropna(subset=['date', 'close']).drop_duplicates('date').sort_values('date')
    hist = hist[hist['date'] >= START_DATE].reset_index(drop=True)

    price = float(hist['close'].iloc[-1])
    price_prev = float(hist['close'].iloc[-2]) if len(hist) > 1 else price
    price_chg_pct = (price / price_prev - 1) * 100 if price_prev else 0.0

    return {
        'as_of': nav_df['date'].iloc[-1],
        'code': ETF_CODE,
        'name': name,
        'price': round(price, 3),
        'prev': round(price_prev, 3),
        'chg_pct': round(price_chg_pct, 2),
        'nav': round(nav, 4),
        'nav_date': nav_df['date'].iloc[-1],
        'nav_chg_pct': round(nav_chg_pct, 2),
        'history': {
            'dates': nav_df['date'].tolist(),
            'nav': [round(float(v), 4) for v in nav_df['nav']],
        },
    }


# ------------------------------------------------------------------ 有色金属 ETF
def fetch_nonferrous_etf():
    """有色金属 ETF（512400）前复权收盘价走势。"""
    df = _etf_price_frame(
        retry(lambda: ak.fund_etf_hist_sina(symbol=NONFERROUS_ETF[0])),
        NONFERROUS_ETF[0],
    )
    if df.empty:
        raise ValueError('%s 无数据' % NONFERROUS_ETF[1])
    price = float(df['close'].iloc[-1])
    prev = float(df['close'].iloc[-2]) if len(df) > 1 else price
    chg_pct = (price / prev - 1) * 100 if prev else 0.0
    return {
        'as_of': df['date'].iloc[-1],
        'code': NONFERROUS_ETF[0][-6:],
        'name': NONFERROUS_ETF[1],
        'price': round(price, 3),
        'prev': round(prev, 3),
        'chg_pct': round(chg_pct, 2),
        'history': {
            'dates': df['date'].tolist(),
            'close': [round(float(v), 3) for v in df['close']],
        },
    }


# ------------------------------------------------------------------ A 股资金面
def _cn10_frame(bond):
    """从债券结果中取出中国 10Y 收益率日频序列，用于 ERP。"""
    if not bond:
        return None
    hist_cn = (bond.get('history') or {}).get('cn') or {}
    dates = hist_cn.get('dates') or []
    values = hist_cn.get('y10') or []
    if not dates:
        return None
    df = pd.DataFrame({'date': dates, 'cn10': values})
    df['cn10'] = pd.to_numeric(df['cn10'], errors='coerce')
    df = df.dropna(subset=['cn10']).drop_duplicates('date').sort_values('date')
    df['_dt'] = pd.to_datetime(df['date'])
    return df[['_dt', 'cn10']]


def _fetch_erp(bond):
    """沪深300 盈利收益率 − 10Y 国债收益率（月度），并计算近十年分位。"""
    pe_df = retry(lambda: ak.stock_index_pe_lg(symbol='沪深300'))
    pe_df = pe_df.rename(columns={'日期': 'date', '滚动市盈率': 'pe'})
    pe_df['date'] = pd.to_datetime(pe_df['date'], errors='coerce').dt.strftime('%Y-%m-%d')
    pe_df['pe'] = pd.to_numeric(pe_df['pe'], errors='coerce')
    pe_df = pe_df[['date', 'pe']].dropna().drop_duplicates('date').sort_values('date')
    if pe_df.empty:
        raise ValueError('沪深300 PE 数据为空')
    pe_df['_dt'] = pd.to_datetime(pe_df['date'])

    cn = _cn10_frame(bond)
    if cn is not None and not cn.empty:
        pe_df = pd.merge_asof(
            pe_df.sort_values('_dt'), cn.sort_values('_dt'),
            on='_dt', direction='backward',
        )
    else:
        pe_df['cn10'] = float('nan')

    pe_df['earn'] = 100 / pe_df['pe']
    pe_df['erp'] = (pe_df['earn'] - pe_df['cn10']).round(4)
    valid = pe_df.dropna(subset=['erp'])
    if valid.empty:
        raise ValueError('ERP 无有效数据')

    latest = valid.iloc[-1]
    start_10y = latest['_dt'] - pd.DateOffset(years=10)
    window = valid[valid['_dt'] >= start_10y]['erp']
    percentile = float((window <= latest['erp']).mean() * 100) if len(window) else 50.0

    if percentile <= 30:
        zone = '高'
    elif percentile >= 70:
        zone = '低'
    else:
        zone = '中'

    history = pe_df[pe_df['date'] >= START_DATE]
    return {
        'value': round(float(latest['erp']), 4),
        'date': latest['date'],
        'percentile': round(percentile, 1),
        'zone': zone,
        'pe': round(float(latest['pe']), 2),
        'history': {
            'dates': history['date'].tolist(),
            'erp': series(history, 'erp'),
        },
    }


def _fetch_south():
    """南向资金：每日净买入（亿元）与区间累计。"""
    df = retry(lambda: ak.stock_hsgt_hist_em(symbol='南向资金'))
    df = df.rename(columns={'日期': 'date', '当日成交净买额': 'net'})
    df['date'] = pd.to_datetime(df['date'], errors='coerce').dt.strftime('%Y-%m-%d')
    df['net'] = pd.to_numeric(df['net'], errors='coerce')
    df = df[['date', 'net']].dropna().drop_duplicates('date').sort_values('date')
    df = df[df['date'] >= START_DATE].reset_index(drop=True)
    if df.empty:
        raise ValueError('南向资金无数据')

    df['cum'] = df['net'].cumsum().round(2)
    net20 = float(df['net'].tail(20).sum())
    return {
        'net20': round(net20, 2),
        'cum': round(float(df['cum'].iloc[-1]), 2),
        'date': df['date'].iloc[-1],
        'trend': '流入' if net20 > 0 else '流出',
        'history': {
            'dates': df['date'].tolist(),
            'net': [round(float(v), 2) for v in df['net']],
            'cum': [round(float(v), 2) for v in df['cum']],
        },
    }


def _margin_frame(func):
    df = retry(func)
    df = df.rename(columns={'日期': 'date', '融资买入额': 'buy', '融资余额': 'balance'})
    df['date'] = pd.to_datetime(df['date'], errors='coerce').dt.strftime('%Y-%m-%d')
    df['buy'] = pd.to_numeric(df['buy'], errors='coerce')
    df['balance'] = pd.to_numeric(df['balance'], errors='coerce')
    return df[['date', 'buy', 'balance']].dropna().drop_duplicates('date')


def _fetch_margin():
    """两融：沪深融资余额、融资买入额（亿元）。"""
    sh = _margin_frame(ak.macro_china_market_margin_sh)
    sz = _margin_frame(ak.macro_china_market_margin_sz)
    df = pd.merge(sh, sz, on='date', how='outer', suffixes=('_sh', '_sz')).sort_values('date')
    df['balance'] = (df['balance_sh'] + df['balance_sz']) / 1e8
    df['buy'] = (df['buy_sh'] + df['buy_sz']) / 1e8
    df = df[df['date'] >= START_DATE].dropna(subset=['balance', 'buy']).reset_index(drop=True)
    if df.empty:
        raise ValueError('两融数据为空')

    latest = df.iloc[-1]
    chg20 = None
    if len(df) >= 21:
        chg20 = float(latest['balance'] - df['balance'].iloc[-21])
    return {
        'balance': round(float(latest['balance']), 2),
        'buy': round(float(latest['buy']), 2),
        'date': latest['date'],
        'chg20': round(chg20, 2) if chg20 is not None else None,
        'trend': '回升' if (chg20 or 0) > 0 else '回落',
        'history': {
            'dates': df['date'].tolist(),
            'balance': [round(float(v), 2) for v in df['balance']],
            'buy': [round(float(v), 2) for v in df['buy']],
        },
    }


def _fetch_fund_issue():
    """新发基金月度募集规模（亿份）：偏股 vs 固收。"""
    df = retry(lambda: ak.fund_new_found_em())
    df = df.rename(columns={'成立日期': 'date', '基金类型': 'type', '募集份额': 'shares'})
    df['date'] = pd.to_datetime(df['date'], errors='coerce')
    df['shares'] = pd.to_numeric(df['shares'], errors='coerce')
    df = df.dropna(subset=['date', 'shares', 'type'])
    df = df[df['date'] >= pd.Timestamp(START_DATE)]
    if df.empty:
        raise ValueError('新发基金数据为空')

    df['month'] = df['date'].dt.strftime('%Y-%m')
    equity_mask = df['type'].str.contains('股票型|混合型-偏股', na=False)
    bond_mask = df['type'].str.contains('债券型|混合型-偏债', na=False)

    equity = df[equity_mask].groupby('month')['shares'].sum()
    bond = df[bond_mask].groupby('month')['shares'].sum()
    months = sorted(set(equity.index) | set(bond.index))

    def pick(s, m):
        return round(float(s.get(m, 0.0)), 2)

    return {
        'month': months[-1] if months else None,
        'equity': pick(equity, months[-1]) if months else None,
        'bond': pick(bond, months[-1]) if months else None,
        'history': {
            'months': months,
            'equity': [pick(equity, m) for m in months],
            'bond': [pick(bond, m) for m in months],
        },
    }


def _fetch_etf(symbol, name):
    """行业 ETF：前复权收盘价 + MA20 / MA60，并给出均线形态。"""
    df = _etf_price_frame(
        retry(lambda: ak.fund_etf_hist_sina(symbol=symbol)),
        symbol,
    )
    df['ma20'] = df['close'].rolling(20).mean().round(4)
    df['ma60'] = df['close'].rolling(60).mean().round(4)
    if df.empty:
        raise ValueError('%s 无数据' % name)

    latest = df.iloc[-1]
    chg20 = None
    if len(df) >= 21:
        chg20 = (float(latest['close']) / float(df['close'].iloc[-21]) - 1) * 100
    ma20 = None if pd.isna(latest['ma20']) else float(latest['ma20'])
    ma60 = None if pd.isna(latest['ma60']) else float(latest['ma60'])
    if ma20 is not None and ma60 is not None:
        if latest['close'] > ma20 > ma60:
            state = '多头'
        elif latest['close'] < ma20 < ma60:
            state = '空头'
        else:
            state = '震荡'
    else:
        state = '震荡'

    return {
        'code': symbol[-6:],
        'name': name,
        'price': round(float(latest['close']), 3),
        'date': latest['date'],
        'ma20': round(ma20, 3) if ma20 is not None else None,
        'ma60': round(ma60, 3) if ma60 is not None else None,
        'chg20': round(chg20, 2) if chg20 is not None else None,
        'state': state,
        'history': {
            'dates': df['date'].tolist(),
            'close': [round(float(v), 3) for v in df['close']],
            'ma20': series(df, 'ma20'),
            'ma60': series(df, 'ma60'),
        },
    }


def fetch_ashare(bond):
    """A 股资金流向：ERP、南向、两融、新发基金、行业 ETF。"""
    result = {'as_of': None}
    sub_fetchers = (
        ('erp', lambda: _fetch_erp(bond)),
        ('south', _fetch_south),
        ('margin', _fetch_margin),
        ('fund', _fetch_fund_issue),
    )
    as_of_candidates = []
    for key, func in sub_fetchers:
        try:
            item = func()
            result[key] = item
            d = item.get('date') or item.get('month')
            if d:
                as_of_candidates.append(d)
        except Exception as e:  # noqa: BLE001
            print('[WARN] A股-%s 抓取失败: %s' % (key, e))

    etfs = []
    for symbol, name in ASHARE_ETFS:
        try:
            item = _fetch_etf(symbol, name)
            etfs.append(item)
            if item.get('date'):
                as_of_candidates.append(item['date'])
        except Exception as e:  # noqa: BLE001
            print('[WARN] ETF-%s 抓取失败: %s' % (name, e))

    if etfs:
        result['etfs'] = etfs
        result['tech_etf'] = etfs[0]   # 科创成长 ETF，用于资金面结论

    if len(result) <= 1:
        raise ValueError('A 股数据全部抓取失败')

    result['as_of'] = max(as_of_candidates) if as_of_candidates else None
    return result


# ------------------------------------------------------------------ 数据读写
def load_previous():
    """读取本文件夹缓存（仅同版本 schema），供抓取失败时兜底。"""
    if not os.path.exists(CACHE_PATH):
        return {}
    try:
        with open(CACHE_PATH, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}
    if data.get('schema') != SCHEMA_VERSION:
        return {}
    return data


def save_cache(payload):
    """把本次抓取结果缓存到本文件夹，供下次失败时兜底。"""
    with open(CACHE_PATH, 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, separators=(',', ':'))


def save_js(payload):
    """生成 macro_data.js，供 HTML 直接加载。"""
    block = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
    with open(JS_PATH, 'w', encoding='utf-8') as f:
        f.write('window.MACRO_DATA = %s;\n' % block)


def safe_fetch(name, func, previous):
    try:
        data = func()
        print('[OK]   %s  截至 %s' % (name, data.get('as_of')))
        return data
    except Exception as e:  # noqa: BLE001
        if previous:
            print('[WARN] %s 抓取失败: %s' % (name, e))
            print('       沿用上次数据（截至 %s）' % previous.get('as_of'))
            return previous
        print('[FAIL] %s 抓取失败且无历史数据: %s' % (name, e))
        return None


# ------------------------------------------------------------------ 主函数
def main():
    if not os.path.exists(HTML_PATH):
        raise FileNotFoundError('未找到页面文件: %s' % HTML_PATH)

    print('=' * 64)
    print('宏观分析框架 · 数据更新（日频）  %s' % datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    print('=' * 64)

    previous = load_previous()
    payload = {
        'schema': SCHEMA_VERSION,
        'updated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'range_start': START_DATE,
    }

    bond = safe_fetch('中美国债收益率', fetch_bond, previous.get('bond'))
    if bond:
        payload['bond'] = bond

    if payload.get('bond'):
        bond_etfs = safe_fetch(
            '国债ETF走势', fetch_bond_etfs,
            (previous.get('bond') or {}).get('etfs'),
        )
        if bond_etfs:
            payload['bond']['etfs'] = bond_etfs

    dollar = safe_fetch('美元指数(UDI)', fetch_dollar_index, previous.get('dollar'))
    if dollar:
        payload['dollar'] = dollar

    gold = safe_fetch('国际金价(COMEX)', fetch_gold, previous.get('gold'))
    if gold:
        payload['gold'] = gold

    etf = safe_fetch('黄金股ETF %s' % ETF_CODE, fetch_gold_etf, previous.get('gold_etf'))
    if etf:
        payload['gold_etf'] = etf

    nonferrous = safe_fetch(
        '有色金属ETF %s' % NONFERROUS_ETF[0], fetch_nonferrous_etf,
        previous.get('nonferrous_etf'),
    )
    if nonferrous:
        payload['nonferrous_etf'] = nonferrous

    ashare = safe_fetch(
        'A股资金流向', lambda: fetch_ashare(payload.get('bond') or previous.get('bond')),
        previous.get('ashare'),
    )
    if ashare:
        payload['ashare'] = ashare

    # 缺失字段时保留旧值，避免页面报错
    for key in ('bond', 'gold', 'gold_etf', 'ashare', 'nonferrous_etf'):
        payload.setdefault(key, previous.get(key, {}))

    save_cache(payload)
    save_js(payload)

    print('-' * 64)
    cn = payload['bond'].get('cn', {}) if payload.get('bond') else {}
    us = payload['bond'].get('us', {}) if payload.get('bond') else {}
    for label, item in (
        ('中债 3M ', cn.get('y3m')),
        ('中债 10Y', cn.get('y10')),
        ('中债 30Y', cn.get('y30')),
        ('美债 2M ', us.get('m2')),
        ('美债 10Y', us.get('y10')),
        ('美债 30Y', us.get('y30')),
    ):
        if item:
            print('  %s  %7.4f%%  (%s)' % (label, item['value'], item['date']))
    spread = payload['bond'].get('spread_10y') if payload.get('bond') else None
    if spread is not None:
        print('  中美10Y利差  %7.2f%%' % spread)
    if payload.get('bond'):
        bond_data = payload['bond']
        for label, key in (
            ('中债10Y-1Y', 'cn_10_1'), ('中债10Y-2Y', 'cn_10_2'),
            ('美债10Y-2Y', 'us_10_2'), ('美债10Y-3M', 'us_10_3'),
        ):
            item = (bond_data.get('spreads') or {}).get(key)
            if item:
                print('  %s  %7.3f%%  %s' % (label, item['value'], item['state']))
        for label, key in (('中国实际利率', 'cn'), ('美国实际利率', 'us')):
            item = (bond_data.get('real') or {}).get(key)
            if item:
                print('  %s  %7.2f%%  (CPI %s)' % (label, item['value'], item.get('cpi')))
        fwd = bond_data.get('forward') or {}
        if fwd.get('cn_1y1y'):
            print('  中债1Y远期1Y  %7.2f%%' % fwd['cn_1y1y']['value'])
        if fwd.get('us_2y8y'):
            print('  美债2Y远期8Y  %7.2f%%' % fwd['us_2y8y']['value'])
        pol = bond_data.get('policy')
        if pol:
            print('  隐含%s概率  %6.1f%%  (2M %.3f%% vs 目标 %.3f%%)' % (
                pol['direction'], abs(pol['prob']), pol['m2'], pol['target']))
    if payload.get('gold'):
        print('  国际金价    $ %.2f  (%s)' % (payload['gold']['price'], payload['gold']['date']))
    if payload.get('gold_etf'):
        etf_data = payload['gold_etf']
        print('  黄金股ETF   价格 %.3f  净值 %s  (%s)' % (
            etf_data.get('price', 0), etf_data.get('nav', '--'), etf_data.get('as_of')))

    ashare = payload.get('ashare') or {}
    if ashare:
        erp = ashare.get('erp') or {}
        if erp:
            print('  ERP(沪深300) %6.2f%%  分位 %.0f%%  (%s)' % (
                erp.get('value', 0), erp.get('percentile', 0), erp.get('zone')))
        south = ashare.get('south') or {}
        if south:
            print('  南向资金20日 %6.1f 亿元  %s' % (south.get('net20', 0), south.get('trend')))
        margin = ashare.get('margin') or {}
        if margin:
            print('  两融余额 %.0f 亿元  %s' % (margin.get('balance', 0), margin.get('trend')))
        tech = ashare.get('tech_etf') or {}
        if tech:
            print('  科技ETF %s  %.3f  %s' % (tech.get('code'), tech.get('price', 0), tech.get('state')))

    print('-' * 64)
    print('数据文件: %s' % JS_PATH)
    print('缓存文件: %s' % CACHE_PATH)

    if '--open' in sys.argv:
        webbrowser.open('file:///' + HTML_PATH.replace('\\', '/'))


if __name__ == '__main__':
    main()
