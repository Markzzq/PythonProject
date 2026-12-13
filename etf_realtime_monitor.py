# -*- coding: utf-8 -*-
"""
ETF 核心池实时涨跌幅监控（数据源：同花顺 iFinD）
- 读取 etf_core_list.xlsx 的 ETF 列表
- prepare : 生成同花顺行情接口所需的分批证券代码（供自动化调用 MCP 取数）
- ingest  : 接收同花顺返回的涨跌幅数据，追加到当日 JSON 快照并渲染 HTML
- 图表：每条 ETF 一条折线（横轴时间、纵轴涨跌幅%，默认不显示数值，鼠标悬停才显示），
        右侧表格展示当前涨幅 TOP5 / 跌幅 TOP5 ETF

由 WorkBuddy 自动化在交易时段(9:25起每10分钟)调度：
  python etf_realtime_monitor.py prepare
  python etf_realtime_monitor.py ingest <quotes.json>
"""
import os
import re
import sys
import json
import csv
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
CSV_PATH = os.path.join(BASE, 'etf_core_list.xlsx')
DATA_DIR = os.path.join(BASE, 'etf_realtime_data')
HTML_PATH = os.path.join(BASE, 'etf_core_realtime.html')
ECHARTS_PATH = os.path.join(BASE, 'echarts.min.js')

BATCH_SIZE = 10  # 同花顺 security_highfreq_quotes 单次上限


# ---------------------------------------------------------------- 基础工具
def load_etf_list():
    """读取 ETF 列表: [(local_code, name), ...]，local_code 形如 sh561990"""
    items = []
    import pandas as pd
    df = pd.read_excel(CSV_PATH, dtype=str)
    for _, row in df.iterrows():
        code = str(row.get('代码', '')).strip().lower()
        if not code:
            continue
        name = str(row.get('名称', '')).strip() if '名称' in df.columns else code
        if re.match(r'^(sh|sz|bj)\d+', code):
            items.append((code, name))
    return items


def to_ifind(local_code):
    """sh561990 -> 561990.SH ; sz159249 -> 159249.SZ"""
    m = re.match(r'^(sh|sz|bj)(\d+)', local_code)
    if not m:
        return local_code
    return m.group(2) + '.' + m.group(1).upper()


def from_ifind(ifind_code):
    """561990.SH -> sh561990"""
    m = re.match(r'^(\d+)\.(SH|SZ|BJ)$', ifind_code, re.I)
    if not m:
        return ifind_code
    return m.group(2).lower() + m.group(1)


# ---------------------------------------------------------------- 数据存取
def load_day_data(date_str):
    path = os.path.join(DATA_DIR, date_str + '.json')
    if os.path.exists(path):
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    return {'date': date_str, 'meta': {}, 'snapshots': []}


def save_day_data(date_str, data):
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, date_str + '.json')
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False)


# ---------------------------------------------------------------- prepare
def prepare():
    """输出同花顺分批代码清单，供自动化逐批调用 MCP。"""
    etfs = load_etf_list()
    codes = [to_ifind(c) for c, _ in etfs]
    batches = [codes[i:i + BATCH_SIZE] for i in range(0, len(codes), BATCH_SIZE)]
    print(json.dumps({
        'total': len(codes),
        'batches': [','.join(b) for b in batches],
        'local_codes': {to_ifind(c): c for c, _ in etfs},
        'names': {to_ifind(c): n for c, n in etfs},
    }, ensure_ascii=False))


# ---------------------------------------------------------------- ingest
def _parse_quote_value(v):
    """把涨跌幅解析成 float，失败返回 None。"""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace('%', '')
    try:
        return float(s)
    except ValueError:
        return None


def ingest(quotes, names=None, quote_time=None):
    """
    接受同花顺涨跌幅数据并追加快照。
    quotes: {ifind_code: pct, ...}  或  {ifind_code: {'pct':..,'name':..}, ...}
    """
    now = datetime.now()
    etfs = load_etf_list()
    fallback_names = dict(etfs)

    data = load_day_data(now.strftime('%Y-%m-%d'))

    changes = {}
    for code, val in quotes.items():
        local = from_ifind(code.strip())
        if isinstance(val, dict):
            pct = _parse_quote_value(val.get('pct'))
            nm = val.get('name')
        else:
            pct = _parse_quote_value(val)
            nm = None
        if pct is None:
            continue
        changes[local] = round(pct, 4)
        if nm:
            fallback_names[local] = nm

    # 名称映射（优先同花顺返回，其次 CSV）
    for local, nm in fallback_names.items():
        data['meta'][local] = {'name': nm}
    if names:
        for code, nm in names.items():
            local = from_ifind(code.strip())
            if local in data['meta']:
                data['meta'][local]['name'] = nm

    if not changes:
        print('[ingest] 无有效涨跌幅数据，未写入快照')
        return None

    hhmm = quote_time or now.strftime('%H:%M')
    snapshot = {'time': hhmm, 'changes': changes}
    # 按时间覆盖或插入，保持时间升序（兼容补录/乱序触发）
    replaced = False
    for i, s in enumerate(data['snapshots']):
        if s['time'] == hhmm:
            data['snapshots'][i] = snapshot
            replaced = True
            break
    if not replaced:
        data['snapshots'].append(snapshot)
        data['snapshots'].sort(key=lambda s: s['time'])

    save_day_data(data['date'], data)
    print(f'[ingest] 追加快照 {hhmm}: {len(changes)}/{len(etfs)} 只ETF, 今日快照数 {len(data["snapshots"])}')
    return data


# ---------------------------------------------------------------- 图表渲染
def build_rank_tables(data):
    """根据最新快照构建涨/跌 TOP5 表格 HTML"""
    snaps = data['snapshots']
    if not snaps:
        return '<p style="color:#999">暂无数据</p>', '<p style="color:#999">暂无数据</p>'
    latest = snaps[-1]['changes']
    items = [(code, pct) for code, pct in latest.items()]
    items.sort(key=lambda x: -x[1])

    def table(rows, color):
        rows_html = ''
        for rank, (code, pct) in enumerate(rows, 1):
            name = data['meta'].get(code, {}).get('name', code)
            rows_html += (
                f'<tr><td class="rk">{rank}</td><td class="cd">{code.upper()}</td>'
                f'<td class="nm">{name}</td><td class="pc" style="color:{color}">{pct:+.2f}%</td></tr>'
            )
        return ('<table><tr><th>#</th><th>代码</th><th>名称</th><th>涨跌幅</th></tr>'
                + rows_html + '</table>')

    top_gain = table(items[:5], '#c0392b')
    top_loss = table(sorted(items, key=lambda x: x[1])[:5], '#0e8a5f')
    return top_gain, top_loss


HTML_TEMPLATE = '''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>核心ETF实时涨跌幅监控</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: "Microsoft YaHei", "PingFang SC", sans-serif; background: #f5f6fa; color: #2c3e50; }
  .header { display: flex; justify-content: space-between; align-items: center;
            padding: 12px 20px; background: #1f2d3d; color: #fff; }
  .header h1 { font-size: 18px; font-weight: 600; }
  .header .info { font-size: 13px; color: #b8c7dd; }
  .header .info b { color: #ffd04b; }
  .layout { display: flex; gap: 12px; padding: 12px; align-items: stretch; }
  .chart-box { flex: 1 1 78%; min-width: 0; background: #fff; border-radius: 8px;
               box-shadow: 0 1px 4px rgba(0,0,0,.08); padding: 8px; }
  #chart { width: 100%; height: 880px; }
  .side { flex: 0 0 330px; display: flex; flex-direction: column; gap: 12px; }
  .card { background: #fff; border-radius: 8px; box-shadow: 0 1px 4px rgba(0,0,0,.08); padding: 12px; }
  .card h2 { font-size: 15px; margin-bottom: 8px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th { background: #f0f2f5; padding: 6px 4px; text-align: left; font-weight: 600; }
  td { padding: 6px 4px; border-bottom: 1px solid #f0f2f5; }
  td.rk { width: 22px; color: #909399; }
  td.cd { color: #606266; font-family: Consolas, monospace; }
  td.nm { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 138px; }
  td.pc { text-align: right; font-weight: 700; font-variant-numeric: tabular-nums; }
  .tip { font-size:12px;color:#909399;line-height:1.7; }
</style>
</head>
<body>
<div class="header">
  <h1>核心ETF实时涨跌幅监控（交易时段每10分钟刷新）</h1>
  <div class="info">交易日 <b>__DATE__</b> ｜ 最后更新 <b>__UPDATE__</b> ｜ 快照数 <b>__COUNT__</b></div>
</div>
<div class="layout">
  <div class="chart-box"><div id="chart"></div></div>
  <div class="side">
    <div class="card"><h2>🔴 涨幅 TOP5</h2>__TOP_GAIN__</div>
    <div class="card"><h2>🟢 跌幅 TOP5</h2>__TOP_LOSS__</div>
    <div class="card tip">
      横轴=时间，纵轴=涨跌幅(%)。每条折线代表一只ETF。<br>
      默认不显示数值，鼠标悬停到折线数据点才显示该ETF在该时点的涨跌幅。<br>
      悬停时当前折线高亮，其余淡化。数据源：同花顺 iFinD。
    </div>
  </div>
</div>
<script>__ECHARTS__</script>
<script>
var DATA = __DATA__;
var chart = echarts.init(document.getElementById('chart'));
var times = DATA.times;
var codes = Object.keys(DATA.series);
// 为每条线生成区分度较高的颜色
function hsv2rgb(h, s, v){
  var i = Math.floor(h*6), f = h*6 - i, p = v*(1-s), q = v*(1-f*s), t = v*(1-(1-f)*s), r,g,b;
  switch(i%6){case 0:r=v,g=t,b=p;break;case 1:r=q,g=v,b=p;break;case 2:r=p,g=v,b=t;break;
    case 3:r=p,g=q,b=v;break;case 4:r=t,g=p,b=v;break;default:r=v,g=p,b=q;}
  return 'rgb('+Math.round(r*255)+','+Math.round(g*255)+','+Math.round(b*255)+')';
}
var series = codes.map(function (code, idx) {
  var name = (DATA.meta[code] && DATA.meta[code].name) || code;
  return {
    name: name + '(' + code.toUpperCase() + ')',
    type: 'line',
    data: DATA.series[code],
    showSymbol: false,
    symbol: 'circle',
    symbolSize: 6,
    lineStyle: { width: 1, opacity: 0.75, color: hsv2rgb((idx*0.61803398875)%1, 0.72, 0.95) },
    itemStyle: { color: hsv2rgb((idx*0.61803398875)%1, 0.72, 0.95) },
    emphasis: { focus: 'series', lineStyle: { width: 3, opacity: 1 } },
    z: 2
  };
});
var option = {
  animation: false,
  tooltip: {
    trigger: 'item',
    confine: true,
    backgroundColor: 'rgba(50,50,50,.92)',
    borderWidth: 0,
    textStyle: { color: '#fff', fontSize: 12 },
    formatter: function (p) {
      var v = (p.value === null || p.value === undefined) ? '--'
              : (p.value >= 0 ? '+' : '') + Number(p.value).toFixed(2) + '%';
      return p.seriesName + '<br/>' + p.name + '　涨跌幅: <b>' + v + '</b>';
    }
  },
  grid: { left: 58, right: 20, top: 24, bottom: 42 },
  xAxis: { type: 'category', data: times, boundaryGap: false,
           axisLabel: { color: '#606266', interval: 'auto' } },
  yAxis: { type: 'value', axisLabel: { formatter: '{value}%', color: '#606266' },
           splitLine: { lineStyle: { color: '#ebeef5' } } },
  series: series
};
chart.setOption(option);
window.addEventListener('resize', function () { chart.resize(); });
</script>
</body>
</html>'''


def render_html(data):
    with open(ECHARTS_PATH, 'r', encoding='utf-8') as f:
        echarts_js = f.read()

    top_gain, top_loss = build_rank_tables(data)
    payload = {
        'meta': data['meta'],
        'times': [s['time'] for s in data['snapshots']],
        'series': {code: [s['changes'].get(code) for s in data['snapshots']]
                   for code in data['meta']},
    }
    data_json = json.dumps(payload, ensure_ascii=False)

    html = (HTML_TEMPLATE
            .replace('__ECHARTS__', echarts_js)
            .replace('__DATA__', data_json)
            .replace('__DATE__', data['date'])
            .replace('__UPDATE__', data['snapshots'][-1]['time'] if data['snapshots'] else '--:--')
            .replace('__COUNT__', str(len(data['snapshots'])))
            .replace('__TOP_GAIN__', top_gain)
            .replace('__TOP_LOSS__', top_loss))
    with open(HTML_PATH, 'w', encoding='utf-8') as f:
        f.write(html)
    print(f'HTML 已更新: {HTML_PATH}')


def main():
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    args = sys.argv[1:]
    if not args:
        print('用法:')
        print('  python etf_realtime_monitor.py prepare              # 输出同花顺分批代码')
        print('  python etf_realtime_monitor.py ingest <quotes.json>  # 注入涨跌幅数据并渲染')
        return
    cmd = args[0]
    if cmd == 'prepare':
        prepare()
    elif cmd == 'ingest':
        if len(args) < 2:
            print('ingest 需要数据文件路径')
            return
        with open(args[1], 'r', encoding='utf-8') as f:
            payload = json.load(f)
        # 兼容 {"quotes":{...},"names":{...},"time":...} 与纯字典两种格式
        if isinstance(payload, dict) and 'quotes' in payload:
            data = ingest(payload['quotes'], payload.get('names'), payload.get('time'))
        else:
            data = ingest(payload)
        if data:
            render_html(data)
    else:
        print('未知命令:', cmd)


if __name__ == '__main__':
    main()
