# -*- coding: utf-8 -*-
"""
券商股债比价模型(沪深300 / 中证A500 × 两类指标)
=================================================
四个按钮, 通过切换查看各指标:
    沪深300        : 沪深300股息率 − 10年期国债收益率          (差值, %)
    沪深300 PE 倒数: 沪深300盈利收益率(1/PE-TTM) − 10年期国债收益率 (差值, %)
    A500 股息率    : 中证A500股息率 − 10年期国债收益率          (算法同上)
    A500 PE 倒数   : 中证A500盈利收益率(1/PE-TTM) − 10年期国债收益率
每张图包含:
    - 左侧Y轴: 对应指数点位(沪深300 / 中证A500) —— 指数类数据统一放左轴
    - 右侧Y轴: 该指标的比价结果与统计量        —— 结果与统计量统一放右轴
        · 指标结果(利差)
        · 滚动均值线(沪深300为3年; A500历史不足3年, 用全部样本)
        · 均值 ±1σ / ±2σ 标准差通道
        · 超出 ±2σ 的极值点(红色标记)
    - 图表下方: 统计分析表(当前值/均值/标准差/±1σ/±2σ/Z分数/历史分位/结论)

两类核心算法(两个指数分别计算):
    FED差值  = 指数盈利收益率(1/PE-TTM) - 10年期国债收益率   (%)
    股息率差值 = 指数股息率 - 10年期国债收益率                 (%)
指标越高 -> 股票相对债券越便宜(越值得超配); 越低 -> 债券占优。

数据源(akshare):
    国债收益率: bond_zh_us_rate (中国国债收益率10年, 日频)
    指数 PE   : stock_index_pe_lg (沪深300, 月频); 乐咕接口 (中证A500, 月频)
    指数点位   : stock_zh_index_daily (sh000300 / sh000510, 日频)
    指数股息率 : stock_zh_index_value_csindex (中证估值, 最近~20日快照, 用于锚定)

口径说明(股息率历史): 中证官网股息率仅最近~20日快照, 无法直接取10年历史。
    利用恒等式「股息率 = 派息率 / PE」, 以最新真实股息率锚定 K = div1 * PE(最新),
    再推算历史各日股息率 = K / PE(t)。最新点与真实值一致, 历史趋势仅作参考。

输出: 券商股债比价模型.html (交互网页, 浏览器直接打开)
"""

import os
import json
import datetime

import akshare as ak
import pandas as pd
import plotly.graph_objects as go

# ===================== 全局配置参数 (可按需调整) =====================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# 保留近 10 年数据
START_DATE = f'{datetime.date.today().year - 10}-01-01'
END_DATE = datetime.date.today().strftime('%Y-%m-%d')
OUTPUT_HTML = os.path.join(BASE_DIR, '券商股债比价模型.html')
DATA_DIR = os.path.join(BASE_DIR, 'data_cache')          # 数据本地缓存目录(保存在本文件夹内)
CHART_TITLE = '券商股债比价模型对照'

# 滚动统计窗口(交易日): 约 3 年
ROLL_WINDOW = 750

# 时间粒度开关: (内部键, 按钮文字), 第一项为默认显示
PERIOD_SWITCH = [
    ('daily',   '日线'),
    ('weekly',  '周线'),
    ('monthly', '月线'),
]

# 指数配置: 日线代码 / 中证估值代码 / 乐咕 PE 代码 / 左轴名称
INDEX_CONF = {
    'hs300': {'name': '沪深300', 'daily': 'sh000300', 'csindex': '000300',
              'lg_code': '000300.SH', 'axis': '沪深300 指数点位'},
    'a500':  {'name': '中证A500', 'daily': 'sh000510', 'csindex': '000510',
              'lg_code': '000510.SH', 'axis': '中证A500 指数点位'},
}

# 按钮清单: 四个指标 = 两个指数 × 两类算法(股息率差值 / PE倒数差值)
BUTTON_MODELS = [
    {'group': '沪深300', 'index': 'hs300', 'result_key': 'div_diff',
     'name': '沪深300股息率 − 10年期国债收益率', 'result_name': '股息率-10Y国债(%)',
     'formula': '股息率 − 10年期国债收益率；其中股息率 = 派息率 ÷ PE(TTM)，以中证最新真实股息率锚定',
     'note': ''},
    {'group': '沪深300 PE 倒数', 'index': 'hs300', 'result_key': 'fed_diff',
     'name': '沪深300 PE倒数 − 10年期国债收益率', 'result_name': '盈利收益率-10Y国债(%)',
     'formula': '1 ÷ PE(TTM) × 100% − 10年期国债收益率',
     'note': ''},
    {'group': 'A500 股息率', 'index': 'a500', 'result_key': 'div_diff',
     'name': '中证A500股息率 − 10年期国债收益率', 'result_name': '股息率-10Y国债(%)',
     'formula': '股息率 − 10年期国债收益率；其中股息率 = 派息率 ÷ PE(TTM)，以中证最新真实股息率锚定',
     'note': '中证A500指数2024年9月发布，估值历史约2年，均值/σ按全部可得样本计算'},
    {'group': 'A500 PE 倒数', 'index': 'a500', 'result_key': 'fed_diff',
     'name': '中证A500 PE倒数 − 10年期国债收益率', 'result_name': '盈利收益率-10Y国债(%)',
     'formula': '1 ÷ PE(TTM) × 100% − 10年期国债收益率',
     'note': '中证A500指数2024年9月发布，估值历史约2年，均值/σ按全部可得样本计算'},
]

# 各结果指标对应的曲线颜色
RESULT_COLORS = {
    'div_diff':  '#FB8C00',   # 橙
    'fed_diff':  '#1E88E5',   # 蓝
    'div_ratio': '#00838F',   # 青
    'fed_ratio': '#8E24AA',   # 紫
}
# ====================================================================


def _last_trading_day(ref_date):
    """把日期回退到最近的工作日(简化处理, 不含节假日)。"""
    d = datetime.date.fromisoformat(ref_date)
    while d.weekday() >= 5:
        d -= datetime.timedelta(days=1)
    return d


def _read_cache(path, need_day):
    """读取本地缓存; 若已更新到 need_day 或当天生成则复用, 否则返回 None。"""
    if not os.path.exists(path):
        return None
    try:
        df = pd.read_csv(path, parse_dates=['date'])
        mtime = datetime.date.fromtimestamp(os.path.getmtime(path))
        if (not df.empty
                and (df['date'].max().date() >= need_day or mtime == datetime.date.today())):
            print(f'  [缓存] 复用 {path}')
            return df
    except Exception:
        pass
    return None


def _write_cache(path, df):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        df.to_csv(path, index=False)
    except Exception as e:
        print(f'  [缓存] 写入失败 {path}: {type(e).__name__}')


# ============================================================
# 数据获取(均带本地缓存)
# ============================================================
def fetch_index_daily(tag):
    """指数日线(列: date/close), 多源回退 新浪 -> 腾讯。"""
    conf = INDEX_CONF[tag]
    symbol = conf['daily']
    path = os.path.join(DATA_DIR, f'{symbol}.csv')
    need = _last_trading_day(END_DATE)
    cached = _read_cache(path, need)
    if cached is not None:
        return cached[(cached['date'] >= START_DATE) & (cached['date'] <= END_DATE)].reset_index(drop=True)

    def _sina():
        d = ak.stock_zh_index_daily(symbol=symbol)
        d['date'] = pd.to_datetime(d['date'])
        return d[['date', 'close']]

    def _tx():
        d = ak.stock_zh_index_daily_tx(symbol=symbol)
        d['date'] = pd.to_datetime(d['date'])
        return d[['date', 'close']]

    for name, fn in (('新浪', _sina), ('腾讯', _tx)):
        try:
            d = fn()
            if d is None or d.empty:
                continue
            d = d[(d['date'] >= START_DATE) & (d['date'] <= END_DATE)].sort_values('date')
            if d.empty:
                continue
            print(f'  [源] {name} 提供 {symbol} 日线, 截止 {d["date"].iloc[-1]:%Y-%m-%d}')
            _write_cache(path, d.reset_index(drop=True))
            return d.reset_index(drop=True)
        except Exception as e:
            print(f'  [源] {name} 拉取 {symbol} 失败: {type(e).__name__}')
    return pd.DataFrame(columns=['date', 'close'])


def _legulegu_pe(index_code):
    """乐咕乐股 指数滚动市盈率(月频), 支持任意指数代码(如 000510.SH)。"""
    import requests
    import py_mini_racer
    from akshare.stock_feature.stock_a_pe_and_pb import hash_code
    from akshare.stock_feature.stock_a_indicator import get_cookie_csrf

    js = py_mini_racer.MiniRacer()
    js.eval(hash_code)
    token = js.call('hex', datetime.date.today().isoformat()).lower()
    url = 'https://legulegu.com/api/stockdata/index-basic-pe'
    r = requests.get(url, params={'token': token, 'indexCode': index_code},
                     **get_cookie_csrf(url='https://legulegu.com/stockdata/sz50-ttm-lyr'), timeout=30)
    d = pd.DataFrame(r.json()['data'])
    d = d.rename(columns={'date': 'date', 'addTtmPe': 'pe_ttm', 'close': 'level'})
    d['date'] = pd.to_datetime(d['date'])
    return d[['date', 'pe_ttm', 'level']].dropna(subset=['pe_ttm'])


def fetch_pe_monthly(tag):
    """指数滚动市盈率(TTM), 月频(列: date/pe_ttm/level), 乐咕。"""
    conf = INDEX_CONF[tag]
    path = os.path.join(DATA_DIR, f'{tag}_pe_lg.csv')
    need = _last_trading_day(END_DATE)
    cached = _read_cache(path, need)
    if cached is not None:
        return cached

    if tag == 'hs300':
        d = ak.stock_index_pe_lg(symbol='沪深300')
        d = d.rename(columns={'日期': 'date', '滚动市盈率': 'pe_ttm', '指数': 'level'})
        d['date'] = pd.to_datetime(d['date'])
        d = d[['date', 'pe_ttm', 'level']].dropna(subset=['pe_ttm'])
    else:
        d = _legulegu_pe(conf['lg_code'])
    print(f'  [数据] {conf["name"]} PE(月频): {d["date"].iloc[0]:%Y-%m-%d} ~ {d["date"].iloc[-1]:%Y-%m-%d}, 共 {len(d)} 条')
    _write_cache(path, d)
    return d


def fetch_bond_10y():
    """中国10年期国债收益率, 日频(列: date/y10, 单位 %)。"""
    path = os.path.join(DATA_DIR, 'bond10y.csv')
    need = _last_trading_day(END_DATE)
    cached = _read_cache(path, need)
    if cached is not None:
        return cached[(cached['date'] >= START_DATE)].reset_index(drop=True)

    d = ak.bond_zh_us_rate(start_date=START_DATE.replace('-', ''))
    d = d.rename(columns={'日期': 'date', '中国国债收益率10年': 'y10'})
    d['date'] = pd.to_datetime(d['date'])
    d = d[['date', 'y10']].dropna()
    d = d[d['date'] >= START_DATE].reset_index(drop=True)
    print(f'  [数据] 10年期国债收益率: {d["date"].iloc[0]:%Y-%m-%d} ~ {d["date"].iloc[-1]:%Y-%m-%d}, 共 {len(d)} 条')
    _write_cache(path, d)
    return d


def fetch_dividend_anchor(tag):
    """中证指数估值快照, 返回最新 (股息率%, 市盈率) 用于锚定。"""
    conf = INDEX_CONF[tag]
    path = os.path.join(DATA_DIR, f'{tag}_div_anchor.csv')
    need = _last_trading_day(END_DATE)
    cached = _read_cache(path, need)
    if cached is not None and not cached.empty:
        return float(cached['div1'].iloc[-1]), float(cached['pe1'].iloc[-1])

    d = ak.stock_zh_index_value_csindex(symbol=conf['csindex'])
    d = d.rename(columns={'日期': 'date', '股息率1': 'div1', '市盈率1': 'pe1'})
    d['date'] = pd.to_datetime(d['date'])
    d = d[['date', 'div1', 'pe1']].dropna().sort_values('date')
    _write_cache(path, d)
    print(f'  [数据] {conf["name"]}中证股息率快照最新: 股息率 {d["div1"].iloc[-1]:.2f}% / PE {d["pe1"].iloc[-1]:.2f}')
    return float(d['div1'].iloc[-1]), float(d['pe1'].iloc[-1])


# ============================================================
# 构建各指数的日频序列
# ============================================================
def build_index_series(tag, bond):
    """合并 指数日线 + 10Y国债日频 + PE月频(前向填充), 计算两类比价序列。"""
    conf = INDEX_CONF[tag]
    price = fetch_index_daily(tag)
    pe = fetch_pe_monthly(tag)
    div1, pe1 = fetch_dividend_anchor(tag)

    if price.empty or pe.empty:
        print(f'[终止] {conf["name"]} 指数日线或PE无数据')
        return {}

    # 股息率锚定: 令最新推算股息率 = 中证真实股息率 div1
    pe_last = float(pe['pe_ttm'].iloc[-1])
    k_div = div1 * pe_last

    base = pd.merge(
        price.rename(columns={'close': 'level'}),
        bond, on='date', how='inner'
    ).sort_values('date')
    base['date'] = base['date'].astype('datetime64[ns]')

    pe_sorted = pe.sort_values('date')[['date', 'pe_ttm']].copy()
    pe_sorted['date'] = pe_sorted['date'].astype('datetime64[ns]')
    base = pd.merge_asof(base, pe_sorted, on='date', direction='backward')

    base = base.dropna(subset=['level', 'y10', 'pe_ttm'])
    base = base[(base['y10'] > 0) & (base['pe_ttm'] > 0)].reset_index(drop=True)
    if base.empty:
        print(f'[终止] {conf["name"]} 价格/国债/PE 无对齐数据')
        return {}

    earnings_yield = 100.0 / base['pe_ttm']          # 盈利收益率 %
    div_yield = k_div / base['pe_ttm']                # 推算股息率 %

    def _mk(vals):
        return pd.DataFrame({'date': base['date'], 'close': vals})

    series = {
        'level':      _mk(base['level']),
        'y10':        _mk(base['y10']),
        'fed_diff':   _mk(earnings_yield - base['y10']),
        'fed_ratio':  _mk(earnings_yield / base['y10']),
        'div_diff':   _mk(div_yield - base['y10']),
        'div_ratio':  _mk(div_yield / base['y10']),
    }

    last = base.iloc[-1]
    print(f'[读数] {conf["name"]} {last["date"]:%Y-%m-%d}  指数={last["level"]:.1f}  10Y国债={last["y10"]:.2f}%  '
          f'PE={last["pe_ttm"]:.2f}  盈利收益率={earnings_yield.iloc[-1]:.2f}%  推算股息率={div_yield.iloc[-1]:.2f}%')
    return series


def _df_from(idx, values):
    return pd.DataFrame({'date': pd.to_datetime(idx), 'close': values})


def build_button(series, cfg):
    """
    为某个指标按钮构建:
        specs : 图表曲线(左轴指数点位; 右轴 结果 + 滚动均值 + ±1σ/±2σ + 极值标记)
        stats : 统计分析字典(供图下表格使用)
    """
    conf = INDEX_CONF[cfg['index']]
    res = series[cfg['result_key']]
    s = res.set_index('date')['close'].astype(float)
    idx = s.index
    n = len(s)
    if n >= ROLL_WINDOW:
        rm = s.rolling(ROLL_WINDOW, min_periods=ROLL_WINDOW).mean()
        rs = s.rolling(ROLL_WINDOW, min_periods=ROLL_WINDOW).std()
        roll_label, roll_name = '3年', '滚动均值(3年)'
    else:
        # 历史不足3年(A500): 用全部可得样本的扩展均值/标准差
        rm = s.expanding(min_periods=min(20, n)).mean()
        rs = s.expanding(min_periods=min(20, n)).std()
        roll_label, roll_name = '全部样本', '滚动均值(全部样本)'
    span_years = (idx[-1] - idx[0]).days / 365.25
    pct_label = '近10年分位' if span_years >= 8 else '全部样本分位'
    color = RESULT_COLORS.get(cfg['result_key'], '#333333')

    specs = []
    # 左轴: 指数点位(略细, 让位于结果线)
    specs.append({'df': series['level'], 'name': f'{conf["name"]}指数点位', 'color': '#E53935',
                  'axis': 'y', 'dash': 'solid', 'mode': 'lines', 'width': 1.2})
    # 右轴: 标准差通道先画(作为衬底, 半透明)
    for k, col in ((2, 'rgba(120,144,156,0.55)'), (1, 'rgba(176,190,197,0.55)')):
        specs.append({'df': _df_from(idx, rm + k * rs), 'name': f'均值+{k}σ', 'color': col,
                      'axis': 'y2', 'dash': 'dot', 'mode': 'lines', 'width': 1.0})
        specs.append({'df': _df_from(idx, rm - k * rs), 'name': f'均值-{k}σ', 'color': col,
                      'axis': 'y2', 'dash': 'dot', 'mode': 'lines', 'width': 1.0})
    # 右轴: 滚动均值
    specs.append({'df': _df_from(idx, rm), 'name': roll_name, 'color': '#455A64',
                  'axis': 'y2', 'dash': 'dash', 'mode': 'lines', 'width': 1.4})
    # 右轴: 模型结果(最后画, 最粗, 置顶, 鲜亮)
    specs.append({'df': res, 'name': cfg['result_name'], 'color': color,
                  'axis': 'y2', 'dash': 'solid', 'mode': 'lines', 'width': 3.0})
    # 右轴: 超出 ±2σ 的极值点(最顶层)
    mask = (s > rm + 2 * rs) | (s < rm - 2 * rs)
    ext = s[mask]
    specs.append({'df': _df_from(ext.index, ext.values), 'name': '极值(超±2σ)', 'color': '#C62828',
                  'axis': 'y2', 'dash': 'solid', 'mode': 'markers', 'width': 1.0})

    # 统计分析
    cur = float(s.iloc[-1])
    rm_last = float(rm.iloc[-1]) if pd.notna(rm.iloc[-1]) else float('nan')
    rs_last = float(rs.iloc[-1]) if pd.notna(rs.iloc[-1]) else float('nan')
    if pd.notna(rs_last) and rs_last != 0:
        z = (cur - rm_last) / rs_last
    else:
        z = float('nan')
    pct = float((s <= cur).mean() * 100.0)
    if pct >= 80:
        concl = '股票相对债券占优(性价比高, 分位≥80%)'
    elif pct <= 20:
        concl = '债券占优(股票相对偏贵, 分位≤20%)'
    else:
        concl = '中性(分位处于20%~80%)'

    stats = {
        'group': cfg['group'], 'name': cfg['name'], 'result_name': cfg['result_name'],
        'formula': cfg['formula'], 'note': cfg['note'],
        'axis': conf['axis'], 'roll_label': roll_label, 'pct_label': pct_label,
        'current': cur,
        'level': float(series['level']['close'].iloc[-1]),
        'y10': float(series['y10']['close'].iloc[-1]),
        'roll_mean': rm_last, 'roll_std': rs_last,
        'plus1': rm_last + rs_last, 'minus1': rm_last - rs_last,
        'plus2': rm_last + 2 * rs_last, 'minus2': rm_last - 2 * rs_last,
        'z': z, 'pct': pct, 'conclusion': concl,
    }
    return specs, stats


def resample_series(df, period):
    """日线聚合为 周线/月线 (取每周期最后一个有效值)。"""
    if period == 'daily' or df is None or df.empty:
        return df
    freq = 'W' if period == 'weekly' else 'M'
    tmp = df.copy()
    tmp['_period'] = tmp['date'].dt.to_period(freq)
    out = tmp.groupby('_period')['close'].last().reset_index()
    out['date'] = out['_period'].dt.to_timestamp()
    return out[['date', 'close']]


def _clean_y(vals):
    """NaN -> None(JS null, 折线断开), 其余保留4位。"""
    return [None if (v is None or v != v) else round(float(v), 4) for v in vals]


def build_trace_json(spec, period):
    """把一条 trace 规格转换为可嵌入 HTML 的数据(按周期聚合; 标记点不聚合)。"""
    df = spec['df']
    if df is None or df.empty:
        return None
    if spec.get('mode') == 'markers':
        x = df['date'].dt.strftime('%Y-%m-%d').tolist()
        y = _clean_y(df['close'].tolist())
    else:
        d = resample_series(df, period)
        x = d['date'].dt.strftime('%Y-%m-%d').tolist()
        y = _clean_y(d['close'].tolist())
    return {
        'name': spec['name'], 'color': spec['color'], 'axis': spec['axis'],
        'dash': spec.get('dash', 'solid'), 'mode': spec.get('mode', 'lines'),
        'width': spec.get('width', 1.5), 'x': x, 'y': y,
    }


def build_figure(trace_specs, title, axis_title='沪深300 指数点位'):
    """初始图表(首次渲染): 左轴指数, 右轴复合指标/统计通道。"""
    fig = go.Figure()
    for spec in trace_specs:
        df = spec['df']
        if df is None or df.empty:
            continue
        mode = spec.get('mode', 'lines')
        fig.add_trace(go.Scatter(
            x=df['date'], y=df['close'], mode=mode, name=spec['name'],
            line=dict(color=spec['color'], width=spec.get('width', 1.5), dash=spec.get('dash', 'solid')),
            marker=dict(color=spec['color'], size=8, symbol='circle') if mode == 'markers' else None,
            yaxis=spec.get('axis', 'y'),
            hovertemplate='%{x|%Y-%m-%d}<br>' + spec['name'] + ': %{y:.4f}<extra></extra>',
        ))
    fig.update_layout(
        title=title,
        xaxis=dict(title='时间', rangeslider=dict(visible=True, thickness=0.08)),
        yaxis=dict(title=axis_title, side='left', autorange=True),
        yaxis2=dict(title='模型结果 / 均值±σ', overlaying='y', side='right', autorange=True),
        hovermode='x unified',
        template='plotly_white',
        legend=dict(orientation='h', yanchor='bottom', y=1.02, x=0),
        margin=dict(r=70),
        height=620,
    )
    return fig


# ---------- HTML 模板(占位符替换, 避免与JS/CSS花括号冲突) ----------
HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>__TITLE__</title>
<style>
  body { font-family: "Microsoft YaHei", sans-serif; margin: 20px; }
  #panel { padding: 10px 14px; border: 1px solid #ddd; border-radius: 8px;
           display: inline-block; background: #fafafa; margin-bottom: 8px; }
  #period-panel { padding: 10px 14px; border: 1px solid #ddd; border-radius: 8px;
                  display: inline-block; background: #fafafa; margin-bottom: 8px; margin-left: 10px; }
  .model-btn { padding: 5px 14px; margin: 3px 6px 3px 0; cursor: pointer; font-family: inherit;
               border: 1px solid #bbb; border-radius: 4px; background: #fff; color: #333; }
  .model-btn.active { background: #1565C0; border-color: #1565C0; color: #fff; font-weight: bold; }
  .pd-btn { padding: 4px 14px; margin-right: 6px; cursor: pointer; font-family: inherit;
            border: 1px solid #bbb; border-radius: 4px; background: #fff; color: #333; }
  .pd-btn.active { background: #1E88E5; border-color: #1E88E5; color: #fff; font-weight: bold; }
  .hint { color:#888; font-size:12px; margin: 6px 0; line-height:1.6; }
  #model-info { margin: 10px 0; padding: 10px 14px; border-left: 4px solid #1565C0;
                background: #F3F8FF; font-size: 13px; line-height: 1.9; }
  #model-info .t { font-weight: bold; color: #0D47A1; font-size: 14px; }
  #model-info .k { color: #888; }
  #model-info .note { color: #9E7B00; font-size: 12px; }
  #stats-wrap { margin-top: 10px; }
  table.stats { border-collapse: collapse; font-size: 13px; }
  table.stats th, table.stats td { border: 1px solid #ddd; padding: 5px 14px; text-align: left; }
  table.stats th { background: #f5f5f5; }
  table.stats td.k { color:#555; }
  table.stats td.v { font-weight: bold; }
  table.stats td.d { color:#888; }
  table.stats tr.hl td { background:#FFF8E1; }
</style>
</head>
<body>
<h3>__TITLE__</h3>
<div id="panel">
    <span style="margin-right:14px;color:#666;">选择指标类别:</span>
    __PANEL__
</div>
<div id="period-panel">
    <span style="margin-right:10px;color:#666;">时间粒度:</span>
    __PERIOD_BTNS__
</div>
<div class="hint">
  左轴: 指数点位 &nbsp;|&nbsp; 右轴: 指标值 + 均值±1σ/±2σ &nbsp;|&nbsp; 指标越高, 股票相对债券越便宜
</div>
<div id="model-info"></div>
__CHART_DIV__
<div id="stats-wrap"></div>
<script>
const CHART_DATA = __DATA_JSON__;      // [ {daily:[...], weekly:[...], monthly:[...], stats:{...}}, ... ]
const DEFAULT_PERIOD = '__DEFAULT_PERIOD__';
let curBtn = 0;
let curPeriod = DEFAULT_PERIOD;
const gd = document.getElementById('indexChart');

// 每次重绘都构造一个全新的 layout 对象(不复用 Plotly 渲染后的 gd.layout, 避免合并异常)
function makeLayout(title, axisTitle) {
    return {
        title: { text: title },
        xaxis: { title: '时间', rangeslider: { visible: true, thickness: 0.08 } },
        yaxis: { title: axisTitle, side: 'left', autorange: true },
        yaxis2: { title: '指标值 / 均值±σ', overlaying: 'y', side: 'right', autorange: true },
        hovermode: 'x unified',
        template: 'plotly_white',
        legend: { orientation: 'h', yanchor: 'bottom', y: 1.02, x: 0 },
        margin: { r: 70 },
        height: 620
    };
}

function tracesFor(btnIdx, period) {
    return CHART_DATA[btnIdx][period].map(function (t) {
        // 注意: 不要给 trace 写入值为 undefined 的键(如 marker), Plotly 会把它当作已定义属性而报错
        var tr = {
            x: t.x, y: t.y, type: 'scatter', mode: t.mode, name: t.name,
            line: { color: t.color, width: t.width, dash: t.dash },
            yaxis: t.axis,
            hovertemplate: '%{x}<br>' + t.name + ': %{y:.4f}<extra></extra>',
        };
        if (t.mode === 'markers') {
            tr.marker = { color: t.color, size: 9, symbol: 'circle' };
        }
        return tr;
    });
}

function fmtNum(v, suffix) {
    if (v === null || v === undefined || (typeof v === 'number' && isNaN(v))) return '-';
    if (typeof v === 'number') return v.toFixed(2) + (suffix || '');
    return String(v) + (suffix || '');
}

function renderTable(st) {
    var rows = [
        ['当前结果值', fmtNum(st.current, ''), '核心读数'],
        ['结果指标', st.result_name, ''],
        ['指数点位', fmtNum(st.level, ''), '左轴: 指数'],
        ['10年期国债(%)', fmtNum(st.y10, ''), '输入参考'],
        ['滚动均值(' + st.roll_label + ')', fmtNum(st.roll_mean, ''), '均线'],
        ['滚动标准差σ', fmtNum(st.roll_std, ''), '波动'],
        ['均值+1σ', fmtNum(st.plus1, ''), '偏贵预警'],
        ['均值+2σ', fmtNum(st.plus2, ''), '偏贵极值'],
        ['均值-1σ', fmtNum(st.minus1, ''), ''],
        ['均值-2σ', fmtNum(st.minus2, ''), '股票极便宜'],
        ['当前Z分数', fmtNum(st.z, ''), '相对均值'],
        [st.pct_label, fmtNum(st.pct, '%'), ''],
        ['结论', st.conclusion, '分位判读']
    ];
    var html = '<table class="stats"><tr><th>指标</th><th>数值</th><th>说明</th></tr>';
    rows.forEach(function (r) {
        var hl = (r[0] === '结论' || r[0] === '当前结果值') ? ' class="hl"' : '';
        html += '<tr' + hl + '><td class="k">' + r[0] + '</td><td class="v">' + r[1] +
                '</td><td class="d">' + r[2] + '</td></tr>';
    });
    html += '</table>';
    document.getElementById('stats-wrap').innerHTML = html;
}

function render() {
    var pack = CHART_DATA[curBtn];
    if (!pack) { return; }
    var st = pack.stats;
    Plotly.react(gd, tracesFor(curBtn, curPeriod), makeLayout(st.name, st.axis));
    document.getElementById('model-info').innerHTML =
        '<span class="t">' + st.group + '</span><br>' +
        '<span class="k">选用指标：</span>' + st.name +
        ' &nbsp;&nbsp;<span class="k">计算公式：</span>' + st.formula +
        (st.note ? '<br><span class="note">注：' + st.note + '</span>' : '');
    document.querySelectorAll('.model-btn').forEach(function (b) {
        b.classList.toggle('active', Number(b.dataset.b) === curBtn);
    });
    document.querySelectorAll('#period-panel .pd-btn').forEach(function (b) {
        b.classList.toggle('active', b.dataset.p === curPeriod);
    });
    renderTable(st);
}

document.querySelectorAll('.model-btn').forEach(function (b) {
    b.addEventListener('click', function () { curBtn = Number(b.dataset.b); render(); });
});
document.querySelectorAll('#period-panel .pd-btn').forEach(function (b) {
    b.addEventListener('click', function () { curPeriod = b.dataset.p; render(); });
});
render();   // 首次: 同步标题/高亮/表格
</script>
</body>
</html>"""


def export_html(fig, all_data, output_path=OUTPUT_HTML):
    """导出: 公司·模型 按钮 + 时间粒度按钮 + 图下统计表。"""
    chart_div = fig.to_html(
        full_html=False, include_plotlyjs='cdn', div_id='indexChart',
        config={'scrollZoom': True, 'displaylogo': False},
    )

    btns = []
    for i, cfg in enumerate(BUTTON_MODELS):
        cls = 'model-btn active' if i == 0 else 'model-btn'
        label = cfg['group']
        btns.append(f'<button class="{cls}" data-b="{i}">{label}</button>')
    panel_html = '\n    '.join(btns)

    pbtns = []
    for key, label in PERIOD_SWITCH:
        cls = 'pd-btn active' if key == PERIOD_SWITCH[0][0] else 'pd-btn'
        pbtns.append(f'<button class="{cls}" data-p="{key}">{label}</button>')
    period_btns_html = '\n    '.join(pbtns)

    data_json = json.dumps(all_data, ensure_ascii=False)

    html = (HTML_TEMPLATE
            .replace('__TITLE__', CHART_TITLE)
            .replace('__PANEL__', panel_html)
            .replace('__PERIOD_BTNS__', period_btns_html)
            .replace('__DATA_JSON__', data_json)
            .replace('__DEFAULT_PERIOD__', PERIOD_SWITCH[0][0])
            .replace('__CHART_DIV__', chart_div))

    with open(output_path, 'w', encoding='utf-8') as f:
        f.write(html)
    print(f'[完成] 交互图表已保存: {output_path}')


def main():
    print(f'{CHART_TITLE} - 数据区间 {START_DATE} ~ {END_DATE}')
    bond = fetch_bond_10y()
    series_map = {}
    for tag in INDEX_CONF:
        print(f'--- {INDEX_CONF[tag]["name"]} ---')
        series_map[tag] = build_index_series(tag, bond)
    if not any(series_map.values()):
        print('无有效数据, 终止')
        return

    all_data = []
    first_specs = None
    first_axis = '沪深300 指数点位'
    for cfg in BUTTON_MODELS:
        series = series_map.get(cfg['index']) or {}
        if not series:
            print(f'[跳过] {cfg["group"]}: 数据不足')
            continue
        specs, stats = build_button(series, cfg)
        if not all_data:
            first_specs, first_axis = specs, stats['axis']
        period_dict = {}
        for key, label in PERIOD_SWITCH:
            traces = [build_trace_json(s, key) for s in specs]
            period_dict[key] = [t for t in traces if t is not None]
        period_dict['stats'] = stats
        all_data.append(period_dict)
        print(f'[{cfg["group"]}] {cfg["name"]}: 当前值 {stats["current"]:.4f}  '
              f'均值 {stats["roll_mean"]:.4f}  σ {stats["roll_std"]:.4f}  '
              f'Z {stats["z"]:.2f}  分位 {stats["pct"]:.1f}%  -> {stats["conclusion"]}')

    if not all_data:
        print('无有效指标, 终止')
        return

    title = f'{CHART_TITLE} ({START_DATE} ~ {END_DATE})'
    fig = build_figure(first_specs, title, first_axis)
    export_html(fig, all_data)


if __name__ == '__main__':
    main()
