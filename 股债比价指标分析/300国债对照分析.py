# -*- coding: utf-8 -*-
"""
300国债对照分析
==============
功能: 以交互式 HTML 图表展示沪深300指数与上证国债指数的对照及比价走势
    - 横坐标: 时间, 支持 日线 / 周线 / 月线 一键切换
    - 左侧Y轴: 指数收盘点位 (上证指数 / 沪深300 / 上证国债)
    - 右侧Y轴: 比价 = 沪深300指数(000300) / 上证国债指数(000012)
    - 顶部多选框: 勾选/取消任意指标进行组合对比, 各指标以颜色区分
    - 图表下方范围滑动条(rangeslider): 可左右拖动选择/缩放时间窗
    - 支持鼠标滚轮缩放图表

口径说明:
    比价 = 沪深300收盘点位 / 上证国债指数收盘点位, 按交易日对齐后逐日相除
    比价上行表示股票相对债券走强, 下行表示债券相对股票走强

数据源: akshare (新浪 -> 腾讯 -> 东财 多源自动回退)
输出:   300国债对照分析.html (交互网页, 浏览器直接打开)
"""

import os
import json
import datetime

import akshare as ak
import pandas as pd
import plotly.graph_objects as go

# ===================== 全局配置参数 (可按需调整) =====================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

START_DATE = '2010-01-01'                                   # 数据起始日期
END_DATE = datetime.date.today().strftime('%Y-%m-%d')       # 数据截止日期(默认今天)
OUTPUT_HTML = os.path.join(BASE_DIR, '300国债对照分析.html')  # 输出HTML文件路径
DATA_DIR = os.path.join(BASE_DIR, 'data_cache')               # 下载数据本地缓存目录(保存在本文件夹内)
CHART_TITLE = '300国债对照分析'                              # 图表/网页标题

# 时间粒度开关: (内部键, 按钮文字), 顺序即页面按钮顺序, 第一项为默认显示
PERIOD_SWITCH = [
    ('daily',   '日线'),
    ('weekly',  '周线'),
    ('monthly', '月线'),
]

# 左侧Y轴指数(新浪格式代码)
SSE_INDEX_CODE = 'sh000001'      # 上证指数
SSE_INDEX_NAME = '上证指数'
SSE_INDEX_COLOR = '#E53935'      # 红

HS300_INDEX_CODE = 'sh000300'    # 沪深300指数
HS300_INDEX_NAME = '沪深300'
HS300_INDEX_COLOR = '#1E88E5'    # 蓝

# 右侧Y轴比价: 沪深300 / 上证国债
BOND_INDEX_CODE = 'sh000012'     # 上证国债指数
BOND_INDEX_NAME = '上证国债'
BOND_INDEX_COLOR = '#43A047'     # 绿
RATIO_NAME = '沪深300/上证国债比价'
RATIO_COLOR = '#8E24AA'          # 紫
# ====================================================================


def _last_trading_day(ref_date):
    """把日期回退到最近的工作日(简化处理, 不含节假日)。"""
    d = datetime.date.fromisoformat(ref_date)
    while d.weekday() >= 5:
        d -= datetime.timedelta(days=1)
    return d


def fetch_index_daily(code, start_date=START_DATE, end_date=END_DATE):
    """
    拉取单个指数的日线全历史, 截取 [start_date, end_date] 区间。
    多数据源回退: 新浪 -> 腾讯 -> 东财, 取数据最新的一份。
    本地缓存: 数据保存在 DATA_DIR/<code>.csv; 缓存已到最近交易日或当天已拉取时直接复用, 否则重新下载。
    返回 DataFrame(列: date/close), 按日期升序。
    """
    plain_code = code[2:] if code[:2].isalpha() else code

    # 1. 尝试本地缓存
    cache_path = os.path.join(DATA_DIR, f'{code}.csv')
    need_day = _last_trading_day(end_date)
    if os.path.exists(cache_path):
        try:
            cached = pd.read_csv(cache_path, parse_dates=['date'])
            cache_mtime = datetime.date.fromtimestamp(os.path.getmtime(cache_path))
            if (not cached.empty
                    and (cached['date'].max().date() >= need_day
                         or cache_mtime == datetime.date.today())):
                print(f'  [缓存] {code} 复用 {cache_path}')
                return cached[(cached['date'] >= start_date) &
                              (cached['date'] <= end_date)].reset_index(drop=True)
        except Exception:
            pass  # 缓存损坏则重新下载

    def _norm_sina_tx(df):
        df = df.rename(columns={'date': 'date', 'close': 'close'})
        df['date'] = pd.to_datetime(df['date'])
        return df[['date', 'close']]

    def _norm_em(df):
        # 东财字段为中文
        col_map = {'日期': 'date', '收盘': 'close'}
        df = df.rename(columns=col_map)
        df['date'] = pd.to_datetime(df['date'])
        return df[['date', 'close']]

    sources = [
        ('新浪', lambda: _norm_sina_tx(ak.stock_zh_index_daily(symbol=code))),
        ('腾讯', lambda: _norm_sina_tx(ak.stock_zh_index_daily_tx(symbol=code))),
        ('东财', lambda: _norm_em(ak.index_zh_a_hist(
            symbol=plain_code, period='daily',
            start_date=start_date.replace('-', ''), end_date=end_date.replace('-', '')))),
    ]

    cutoff = pd.Timestamp(end_date) - pd.Timedelta(days=45)  # 数据尾部需在45天内, 否则换下一个源

    def _save(df):
        """把下载到的日线数据保存到本文件夹的缓存目录。"""
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            df.to_csv(cache_path, index=False)
        except Exception as e:
            print(f'  [缓存] {code} 写入失败: {type(e).__name__}')

    best = None
    for name, fn in sources:
        try:
            df = fn()
            if df is None or df.empty:
                continue
            df = df[(df['date'] >= start_date) & (df['date'] <= end_date)]
            df = df.sort_values('date').reset_index(drop=True)
            if df.empty:
                continue
            if best is None or df['date'].iloc[-1] > best['date'].iloc[-1]:
                best = df
            if df['date'].iloc[-1] >= cutoff:
                print(f'  [源] {name} 提供 {code} 数据, 截止 {df["date"].iloc[-1]:%Y-%m-%d}')
                _save(df)
                return df
        except Exception as e:
            print(f'  [源] {name} 拉取 {code} 失败: {type(e).__name__}')
    if best is not None:
        _save(best)
    return best


def compute_ratio(stock_df, bond_df):
    """
    计算比价: 沪深300收盘点位 / 上证国债指数收盘点位。
    stock_df / bond_df 均为 DataFrame(列: date/close), 按交易日 inner join 对齐后逐日相除。
    返回 DataFrame(列: date/close), 按日期升序。
    """
    stock = stock_df[['date', 'close']].rename(columns={'close': 'stock'})
    bond = bond_df[['date', 'close']].rename(columns={'close': 'bond'})
    merged = pd.merge(stock, bond, on='date', how='inner')
    merged = merged[(merged['bond'] > 0) & merged['stock'].notna()].copy()
    merged['close'] = merged['stock'] / merged['bond']
    return merged[['date', 'close']].sort_values('date').reset_index(drop=True)


def resample_series(df, period):
    """
    将日线序列聚合为 周线 / 月线 (取每个周期内最后一个交易日的收盘值)。
    period: 'daily' | 'weekly' | 'monthly'
    """
    if period == 'daily' or df is None or df.empty:
        return df
    freq = 'W' if period == 'weekly' else 'M'
    tmp = df.copy()
    tmp['_period'] = tmp['date'].dt.to_period(freq)
    out = tmp.groupby('_period')['close'].last().reset_index()
    out['date'] = out['_period'].dt.to_timestamp()
    return out[['date', 'close']]


def build_trace_json(spec, period):
    """
    把一条 trace 规格转换为可嵌入 HTML 的 JSON 数据(按指定周期聚合)。
    spec: {'df','name','color','axis','dash'}
    """
    df = resample_series(spec['df'], period)
    return {
        'name': spec['name'],
        'color': spec['color'],
        'axis': spec['axis'],
        'dash': spec['dash'],
        'x': df['date'].dt.strftime('%Y-%m-%d').tolist(),
        'y': [round(float(v), 4) for v in df['close'].tolist()],
    }


def build_figure(trace_specs):
    """
    trace_specs: [{'df': DataFrame, 'name': str, 'color': str, 'axis': 'y'|'y2', 'dash': str}, ...]
    按顺序添加折线, axis='y2' 的 trace 绑定到右侧Y轴; x轴启用下方范围滑动条。
    """
    fig = go.Figure()
    for spec in trace_specs:
        df = spec['df']
        if df is None or df.empty:
            continue
        axis = spec.get('axis', 'y')
        dash = spec.get('dash', 'solid')
        fig.add_trace(go.Scatter(
            x=df['date'], y=df['close'],
            mode='lines', name=spec['name'],
            line=dict(color=spec['color'], width=1.5, dash=dash),
            yaxis=axis,
            hovertemplate='%{x|%Y-%m-%d}<br>数值: %{y:.4f}<extra>' + spec['name'] + '</extra>',
        ))

    fig.update_layout(
        title=CHART_TITLE + f' ({START_DATE} 至今)',
        xaxis=dict(
            title='时间',
            rangeslider=dict(visible=True, thickness=0.08),   # 图表下方范围滑动条
        ),
        yaxis=dict(title='指数点位', side='left'),
        yaxis2=dict(title='沪深300/上证国债 比价', overlaying='y', side='right'),
        hovermode='x unified',
        template='plotly_white',
        legend=dict(orientation='h', yanchor='bottom', y=1.02, x=0),
        margin=dict(r=70),
        height=650,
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
  .pd-btn { padding: 4px 14px; margin-right: 6px; cursor: pointer; font-family: inherit;
            border: 1px solid #bbb; border-radius: 4px; background: #fff; color: #333; }
  .pd-btn.active { background: #1E88E5; border-color: #1E88E5; color: #fff; font-weight: bold; }
  .hint { color:#888; font-size:12px; margin: 6px 0; }
</style>
</head>
<body>
<h3>__TITLE__</h3>
<div id="panel">
    <span style="margin-right:14px;color:#666;">勾选需要对比的指标:</span>
    __PANEL__
</div>
<div id="period-panel">
    <span style="margin-right:10px;color:#666;">时间粒度:</span>
    __PERIOD_BTNS__
</div>
<div class="hint">左侧Y轴: 指数点位(上证指数/沪深300/上证国债) &nbsp;|&nbsp; 右侧Y轴: 沪深300/上证国债 比价 &nbsp;|&nbsp;
下方滑动条可拖动缩放时间窗, 也可用鼠标滚轮缩放</div>
__CHART_DIV__
<script>
const CHART_DATA = __DATA_JSON__;
let currentPeriod = '__DEFAULT_PERIOD__';
const gd = document.getElementById('indexChart');

// 读取当前多选框勾选状态, 生成 visible 数组
function visibleArr() {
    const arr = [];
    document.querySelectorAll('.idx-cb').forEach(function (c) {
        arr.push(c.checked ? true : 'legendonly');
    });
    return arr;
}

// 按周期生成 plotly trace 数组, 并套用多选框勾选状态
function tracesFor(period) {
    const vis = visibleArr();
    return CHART_DATA[period].map(function (t, i) {
        return {
            x: t.x, y: t.y, type: 'scatter', mode: 'lines', name: t.name,
            line: { color: t.color, width: 1.5, dash: t.dash },
            yaxis: t.axis,
            visible: (vis[i] === undefined ? true : vis[i]),
            hovertemplate: '%{x}<br>数值: %{y:.4f}<extra>' + t.name + '</extra>',
        };
    });
}

// 重绘图表(保留当前坐标轴与缩放状态) + 同步按钮高亮
function render(period) {
    currentPeriod = period;
    Plotly.react(gd, tracesFor(period), gd.layout);
    document.querySelectorAll('.pd-btn').forEach(function (b) {
        b.classList.toggle('active', b.dataset.p === period);
    });
}

// 多选框联动
document.querySelectorAll('.idx-cb').forEach(function (cb) {
    cb.addEventListener('change', function () { render(currentPeriod); });
});

// 粒度按钮联动
document.querySelectorAll('.pd-btn').forEach(function (b) {
    b.addEventListener('click', function () { render(b.dataset.p); });
});
</script>
</body>
</html>"""


def export_html(fig, all_items, period_traces, output_path=OUTPUT_HTML):
    """
    fig: 初始(日线)图表, 用于加载plotly.js并完成首次渲染
    all_items: [{'name','color'}, ...] 按 trace 顺序, 生成多选框(颜色与折线一致)
    period_traces: {'daily': [...], 'weekly': [...], 'monthly': [...]} 三套周期数据
    """
    chart_div = fig.to_html(
        full_html=False, include_plotlyjs='cdn', div_id='indexChart',
        config={'scrollZoom': True, 'displaylogo': False},   # 支持鼠标滚轮缩放
    )

    # 多选框
    boxes = []
    for i, item in enumerate(all_items):
        boxes.append(
            f'<label style="color:{item["color"]};font-weight:bold;margin-right:18px;cursor:pointer;">'
            f'<input type="checkbox" class="idx-cb" data-i="{i}" checked '
            f'style="accent-color:{item["color"]};"> {item["name"]}</label>'
        )
    panel_html = '\n    '.join(boxes)

    # 粒度按钮
    btns = []
    for key, label in PERIOD_SWITCH:
        cls = 'pd-btn active' if key == PERIOD_SWITCH[0][0] else 'pd-btn'
        btns.append(f'<button class="{cls}" data-p="{key}">{label}</button>')
    period_btns_html = '\n    '.join(btns)

    data_json = json.dumps(period_traces, ensure_ascii=False)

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
    """
    主流程:
    1. 拉取上证指数、沪深300指数(左轴)与上证国债指数
    2. 计算比价 = 沪深300 / 上证国债(右轴)
    3. 预计算 日线/周线/月线 三套数据
    4. 构建图表并导出带多选框 + 粒度切换 + 范围滑动条的交互HTML
    """
    trace_specs = []
    all_items = []  # 用于生成多选框

    # 1. 上证指数、沪深300、上证国债(左轴)
    for code, name, color in [
        (SSE_INDEX_CODE, SSE_INDEX_NAME, SSE_INDEX_COLOR),
        (HS300_INDEX_CODE, HS300_INDEX_NAME, HS300_INDEX_COLOR),
        (BOND_INDEX_CODE, BOND_INDEX_NAME, BOND_INDEX_COLOR),
    ]:
        df = fetch_index_daily(code)
        if df is None or df.empty:
            print(f'[终止] {code} 无有效指数数据')
            return
        print(f'[数据] {code}: {df["date"].iloc[0]:%Y-%m-%d} ~ '
              f'{df["date"].iloc[-1]:%Y-%m-%d}, 共 {len(df)} 个交易日')
        trace_specs.append({'df': df, 'name': name, 'color': color,
                            'axis': 'y', 'dash': 'solid'})
        all_items.append({'name': name, 'color': color})
        if code == HS300_INDEX_CODE:
            hs300_df = df
        elif code == BOND_INDEX_CODE:
            bond_df = df

    # 2. 比价 = 沪深300 / 上证国债(右轴)
    ratio_df = compute_ratio(hs300_df, bond_df)
    if ratio_df.empty:
        print('[终止] 比价无可对齐日期')
        return
    print(f'[比价] {RATIO_NAME}: 对齐后 {len(ratio_df)} 个交易日, '
          f'当前值 {ratio_df["close"].iloc[-1]:.4f}')

    trace_specs.append({'df': ratio_df, 'name': RATIO_NAME, 'color': RATIO_COLOR,
                        'axis': 'y2', 'dash': 'solid'})
    all_items.append({'name': RATIO_NAME, 'color': RATIO_COLOR})

    # 3. 预计算各周期数据(日/周/月)
    period_traces = {}
    for key, label in PERIOD_SWITCH:
        period_traces[key] = [build_trace_json(spec, key) for spec in trace_specs]
        print(f'[周期] {label}: {len(period_traces[key])} 条曲线, '
              f'每条约 {len(period_traces[key][0]["y"])} 个数据点')

    # 4. 构建图表并导出HTML
    fig = build_figure(trace_specs)      # 初始渲染用日线
    export_html(fig, all_items, period_traces)


if __name__ == '__main__':
    main()
