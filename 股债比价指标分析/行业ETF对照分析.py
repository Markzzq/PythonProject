# -*- coding: utf-8 -*-
"""
行业ETF对照分析
================
从上级目录 etf_core_list.xlsx 读取指定行业/债券 ETF，生成可交互的 HTML 对照图。

指标口径:
    指数化收盘价 = 当日收盘价 / 该ETF首个交易日收盘价 × 100
    各ETF均以自身首个交易日为100，解决不同ETF价格量级不可直接比较的问题。

交互功能:
    - 每只ETF独立勾选/取消勾选，支持全选/全不选
    - 日线 / 周线 / 月线切换
    - 图表下方范围滑动条及鼠标滚轮缩放

数据源: 东方财富 fund_etf_hist_em（前复权）优先，失败时回退新浪 fund_etf_hist_sina（未复权）。
缓存:   高阶指标分析/data_cache，当天或已覆盖最近交易日的缓存直接复用。
输出:   行业ETF对照分析.html
"""

import datetime
import json
import os

import akshare as ak
import pandas as pd
import plotly.graph_objects as go

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ETF_LIST_PATH = os.path.join(os.path.dirname(BASE_DIR), 'etf_core_list.xlsx')
CACHE_DIR = os.path.join(BASE_DIR, 'data_cache')
OUTPUT_HTML = os.path.join(BASE_DIR, '行业ETF对照分析.html')
CHART_TITLE = '行业ETF对照分析'
START_DATE = '2000-01-01'
END_DATE = datetime.date.today().strftime('%Y-%m-%d')

# 名称必须来自 etf_core_list.xlsx；display 为页面上的简短名称。
SELECTED_ETFS = [
    {'display': '有色ETF',     'name': '有色金属ETF南方', 'color': '#B45309'},
    {'display': '新能源ETF',   'name': '新能源ETF南方',   'color': '#16A34A'},
    {'display': '通信ETF',     'name': '通信ETF国泰',     'color': '#2563EB'},
    {'display': '银行ETF',     'name': '银行ETF富国',     'color': '#7C3AED'},
    {'display': '证券ETF',     'name': '证券ETF天弘',     'color': '#DB2777'},
    {'display': '煤炭ETF',     'name': '煤炭ETF国泰',     'color': '#525252'},
    {'display': '科创债ETF',   'name': '科创债ETF国泰',   'color': '#0891B2'},
    {'display': '十年国债ETF', 'name': '十年国债ETF国泰', 'color': '#DC2626'},
    {'display': '利率债新ETF', 'name': '利率债新ETF',     'color': '#65A30D'},
]

PERIOD_SWITCH = [('daily', '日线'), ('weekly', '周线'), ('monthly', '月线')]


def read_selected_etfs():
    """从用户清单读取ETF代码；重名或缺失时明确报告，不擅自替换。"""
    source = pd.read_excel(ETF_LIST_PATH, usecols=['代码', '名称'], dtype=str)
    source['代码'] = source['代码'].str.strip()
    source['名称'] = source['名称'].str.strip()
    selected, missing = [], []
    for cfg in SELECTED_ETFS:
        matched = source[source['名称'] == cfg['name']]
        if matched.empty:
            # 允许清单名称带管理人后缀，例如“利率债新ETFXX”。
            matched = source[source['名称'].str.startswith(cfg['name'], na=False)]
        if len(matched) != 1:
            missing.append(f"{cfg['name']}（匹配到{len(matched)}条）")
            continue
        row = matched.iloc[0]
        selected.append({**cfg, 'code': row['代码'], 'full_name': row['名称']})
    if missing:
        print('[清单警告] 以下ETF未唯一匹配，本次跳过: ' + '；'.join(missing))
    if not selected:
        raise RuntimeError('etf_core_list.xlsx 中没有可用的选定ETF')
    return selected


def _last_weekday(date_text):
    day = datetime.date.fromisoformat(date_text)
    while day.weekday() >= 5:
        day -= datetime.timedelta(days=1)
    return day


def _read_cache(path):
    """缓存已到最近工作日，或今天已更新过，则直接复用。"""
    if not os.path.exists(path):
        return None
    try:
        df = pd.read_csv(path, parse_dates=['date'])
        modified = datetime.date.fromtimestamp(os.path.getmtime(path))
        fresh = (not df.empty and
                 (df['date'].max().date() >= _last_weekday(END_DATE) or
                  modified == datetime.date.today()))
        if fresh:
            print(f'  [缓存] {os.path.basename(path)}')
            return df
    except (ValueError, OSError, KeyError):
        pass
    return None


def _fetch_em(code):
    return ak.fund_etf_hist_em(
        symbol=code[2:], period='daily',
        start_date=START_DATE.replace('-', ''), end_date=END_DATE.replace('-', ''),
        adjust='qfq',
    )


def _fetch_sina(code):
    return ak.fund_etf_hist_sina(symbol=code)


def fetch_etf_daily(etf):
    """获取单只ETF日线，返回 date/close/source，并写入 data_cache。"""
    code = etf['code']
    cache_path = os.path.join(CACHE_DIR, f'etf_{code}.csv')
    cached = _read_cache(cache_path)
    if cached is not None:
        return cached

    errors = []
    for source_name, fetcher, adjust_note in (
        ('东方财富', _fetch_em, '前复权'),
        ('新浪', _fetch_sina, '未复权'),
    ):
        try:
            raw = fetcher(code)
            if raw is None or raw.empty:
                raise ValueError('返回空数据')
            df = raw.rename(columns={'日期': 'date', '收盘': 'close'})
            df['date'] = pd.to_datetime(df['date'])
            df['close'] = pd.to_numeric(df['close'], errors='coerce')
            df = df[['date', 'close']].dropna()
            df = df[(df['date'] >= START_DATE) & (df['date'] <= END_DATE)]
            df = df.sort_values('date').drop_duplicates('date').reset_index(drop=True)
            if df.empty:
                raise ValueError('指定日期范围内无数据')
            df['source'] = f'{source_name}（{adjust_note}）'
            os.makedirs(CACHE_DIR, exist_ok=True)
            df.to_csv(cache_path, index=False)
            print(f'  [数据] {etf["display"]} {code}: {len(df)}条，{source_name}（{adjust_note}）')
            return df
        except Exception as exc:
            errors.append(f'{source_name}: {type(exc).__name__}')
    print(f'  [失败] {etf["display"]} {code}: ' + '，'.join(errors))
    return pd.DataFrame(columns=['date', 'close', 'source'])


def normalize_to_100(df):
    """以首个有效交易日为100，将收盘价转换为可比的指数化序列。"""
    result = df.copy()
    result['close'] = result['close'] / result['close'].iloc[0] * 100.0
    return result


def resample_series(df, period):
    if period == 'daily' or df.empty:
        return df
    freq = 'W' if period == 'weekly' else 'ME'
    return (df.set_index('date')['close'].resample(freq).last().dropna()
            .rename('close').reset_index())


def build_trace(etf, df, period):
    data = resample_series(df, period)
    return {
        'code': etf['code'], 'name': etf['display'], 'color': etf['color'],
        'x': data['date'].dt.strftime('%Y-%m-%d').tolist(),
        'y': [round(float(v), 4) for v in data['close']],
    }


def build_figure(trace_specs):
    fig = go.Figure()
    for etf, df in trace_specs:
        fig.add_trace(go.Scatter(
            x=df['date'], y=df['close'], mode='lines', name=etf['display'],
            line={'color': etf['color'], 'width': 1.8},
            hovertemplate='%{x|%Y-%m-%d}<br>' + etf['display'] + ': %{y:.2f}<extra></extra>',
        ))
    fig.update_layout(**make_layout())
    return fig


def make_layout():
    return {
        'title': {'text': CHART_TITLE + '（各ETF上市首日=100）'},
        'xaxis': {'title': '时间', 'rangeslider': {'visible': True, 'thickness': 0.08}},
        'yaxis': {'title': '指数化收盘价（首个交易日=100）', 'side': 'left', 'autorange': True},
        'hovermode': 'x unified', 'template': 'plotly_white',
        'legend': {'orientation': 'h', 'yanchor': 'bottom', 'y': 1.02, 'x': 0},
        'margin': {'r': 50}, 'height': 650,
    }


HTML_TEMPLATE = r'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>__TITLE__</title>
<style>
  body { font-family: "Microsoft YaHei", sans-serif; margin: 20px; color: #333; }
  #panel, #period-panel { padding: 10px 14px; border: 1px solid #ddd; border-radius: 8px;
      display: inline-block; background: #fafafa; margin: 0 10px 8px 0; vertical-align: top; }
  .pd-btn { padding: 4px 14px; margin-right: 6px; cursor: pointer; font-family: inherit;
      border: 1px solid #bbb; border-radius: 4px; background: #fff; color: #333; }
  .pd-btn.active { background: #1E88E5; border-color: #1E88E5; color: #fff; font-weight: bold; }
  .etf-cb { margin-right: 16px; font-weight: bold; cursor: pointer; white-space: nowrap;
      display: inline-block; line-height: 28px; }
  .hint { color: #888; font-size: 12px; margin: 6px 0; }
</style>
</head>
<body>
<h3>__TITLE__</h3>
<div id="panel">
  <span style="margin-right:14px;color:#666;">勾选ETF:</span>
  <button id="sel-all-btn" class="pd-btn" style="margin-right:14px;">全选</button>
  __PANEL__
</div>
<div id="period-panel"><span style="margin-right:10px;color:#666;">时间粒度:</span>__PERIOD_BTNS__</div>
<div class="hint">指数化收盘价 = 当日收盘价 ÷ 首个交易日收盘价 × 100；点击复选框显示/隐藏，底部滑动条或滚轮可缩放。</div>
__CHART_DIV__
<script>
const CHART_DATA = __DATA_JSON__;
let currentPeriod = '__DEFAULT_PERIOD__';
const gd = document.getElementById('indexChart');

function makeLayout() {
    return {
        title: { text: '__TITLE__（各ETF上市首日=100）' },
        xaxis: { title: '时间', rangeslider: { visible: true, thickness: 0.08 } },
        yaxis: { title: '指数化收盘价（首个交易日=100）', side: 'left', autorange: true },
        hovermode: 'x unified', template: 'plotly_white',
        legend: { orientation: 'h', yanchor: 'bottom', y: 1.02, x: 0 },
        margin: { r: 50 }, height: 650
    };
}

function checkedMap() {
    const result = {};
    document.querySelectorAll('.etf-cb input').forEach(function (box) {
        result[box.dataset.code] = box.checked;
    });
    return result;
}

function tracesFor(period) {
    const checked = checkedMap();
    // 只返回已勾选trace，避免用legendonly切换时残留旧数据。
    return CHART_DATA[period].filter(function (t) { return checked[t.code]; }).map(function (t) {
        return {
            x: t.x, y: t.y, type: 'scatter', mode: 'lines', name: t.name,
            line: { color: t.color, width: 1.8 },
            hovertemplate: '%{x}<br>' + t.name + ': %{y:.2f}<extra></extra>'
        };
    });
}

function syncAllButton() {
    const boxes = Array.from(document.querySelectorAll('.etf-cb input'));
    const allChecked = boxes.length > 0 && boxes.every(function (box) { return box.checked; });
    document.getElementById('sel-all-btn').textContent = allChecked ? '全不选' : '全选';
}

function render() {
    Plotly.react(gd, tracesFor(currentPeriod), makeLayout());
    document.querySelectorAll('#period-panel .pd-btn').forEach(function (button) {
        button.classList.toggle('active', button.dataset.p === currentPeriod);
    });
    syncAllButton();
}

document.querySelectorAll('.etf-cb input').forEach(function (box) {
    box.addEventListener('change', render);
});
document.querySelectorAll('#period-panel .pd-btn').forEach(function (button) {
    button.addEventListener('click', function () { currentPeriod = button.dataset.p; render(); });
});
document.getElementById('sel-all-btn').addEventListener('click', function () {
    const boxes = Array.from(document.querySelectorAll('.etf-cb input'));
    const allChecked = boxes.every(function (box) { return box.checked; });
    boxes.forEach(function (box) { box.checked = !allChecked; });
    render();
});
render();
</script>
</body>
</html>'''


def export_html(fig, selected, series_map, period_traces):
    chart_div = fig.to_html(
        full_html=False, include_plotlyjs='cdn', div_id='indexChart',
        config={'scrollZoom': True, 'displaylogo': False},
    )
    boxes = []
    for etf in selected:
        if etf['code'] not in series_map:
            continue
        df = series_map[etf['code']]
        tip = f"{etf['full_name']}（{etf['code']}）；{df['source'].iloc[-1]}"
        boxes.append(
            f'<label class="etf-cb" style="color:{etf["color"]}" title="{tip}">'
            f'<input type="checkbox" data-code="{etf["code"]}" checked '
            f'style="accent-color:{etf["color"]}"> {etf["display"]}</label>'
        )
    period_buttons = ''.join(
        f'<button class="pd-btn{" active" if key == PERIOD_SWITCH[0][0] else ""}" '
        f'data-p="{key}">{label}</button>' for key, label in PERIOD_SWITCH
    )
    html = (HTML_TEMPLATE
            .replace('__TITLE__', CHART_TITLE)
            .replace('__PANEL__', '\n  '.join(boxes))
            .replace('__PERIOD_BTNS__', period_buttons)
            .replace('__DATA_JSON__', json.dumps(period_traces, ensure_ascii=False))
            .replace('__DEFAULT_PERIOD__', PERIOD_SWITCH[0][0])
            .replace('__CHART_DIV__', chart_div))
    with open(OUTPUT_HTML, 'w', encoding='utf-8') as file:
        file.write(html)
    print(f'[完成] {OUTPUT_HTML}')


def main():
    print(f'{CHART_TITLE}：读取 {ETF_LIST_PATH}')
    selected = read_selected_etfs()
    series_map = {}
    for etf in selected:
        daily = fetch_etf_daily(etf)
        if daily.empty:
            continue
        series_map[etf['code']] = normalize_to_100(daily)
        normalized = series_map[etf['code']]
        print(f'  {etf["display"]}: {normalized["date"].iloc[0]:%Y-%m-%d} ~ '
              f'{normalized["date"].iloc[-1]:%Y-%m-%d}，当前指数化值 {normalized["close"].iloc[-1]:.2f}')

    trace_specs = [(etf, series_map[etf['code']]) for etf in selected if etf['code'] in series_map]
    if not trace_specs:
        raise RuntimeError('没有可绘制的ETF数据')
    period_traces = {
        key: [build_trace(etf, df, key) for etf, df in trace_specs]
        for key, _ in PERIOD_SWITCH
    }
    fig = build_figure(trace_specs)
    export_html(fig, selected, series_map, period_traces)


if __name__ == '__main__':
    main()
