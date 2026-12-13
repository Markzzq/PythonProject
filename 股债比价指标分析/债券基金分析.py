# -*- coding: utf-8 -*-
"""
债券基金分析
============
筛选口径:
    同类净值均值 = 全部有效债券基金最新单位净值的算术平均值
    净值偏离率   = (基金最新单位净值 - 同类净值均值) / 同类净值均值 × 100%
    仅保留净值高于同类均值的基金，再按偏离率取前15只。

平滑周线偏离信号:
    遍历Excel中每一只债券基金代码，通过 akshare 在线接口获取日频单位净值，并把全部债券基金
    的净值按窗口起点重定基后等权平均，作为“行业均值”曲线。基金与行业均值都先做移动平均
    平滑(默认5日)，再聚合为周线(每周最后值)。
    spread = 基金平滑周线 − 行业均值平滑周线（单位：百分点，>0 表示基金高于行业均值）。
    仅记录正向偏离：当连续3周 spread 均 ≥ 2% 时触发，取该3周中最后一周为首次触发时间。
    触发时间、触发时偏离值与当前偏离值写入Excel末尾三列：
    “偏离时间”“偏离触发偏离值(%)”“当前偏离值”。
    其中“当前偏离值”= 最新一周平滑周线的均线偏离（基金 − 行业均值），仅对已触发基金计算。
    统计窗口为最近一年(365天)；未触发填“未触发”，无数据显示“无数据”。

走势口径:
    使用 akshare 在线日频单位净值，统一换算为累计收益率(%)；不再把不同基金的单位净值
    直接画在一起。每只基金显示两条同色曲线: 基金累计收益率(实线) + 行业均值(虚线)。

交互: 每只基金独立勾选，支持全选/全不选、日/周/月切换、范围滑动及滚轮缩放。
数据源: akshare 在线接口(fund_open_fund_info_em，单位净值走势)，实时拉取，不落盘缓存。
输出: 高阶指标分析/债券基金分析.html。

注意: 单位净值偏离受成立时间、分红和份额折算影响，不代表收益能力。
"""

import concurrent.futures
import json
import os
import re
import threading
import time

import akshare as ak
import pandas as pd
import plotly.graph_objects as go
import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# 复用项目根目录的 Excel 输出助手（去掉“数字以文本存储”的绿色提示）
import sys
sys.path.insert(0, os.path.dirname(BASE_DIR))
from excel_io import save_excel
INPUT_CSV = os.path.join(BASE_DIR, '债券类基金.xlsx')
OUTPUT_HTML = os.path.join(BASE_DIR, '债券基金分析.html')
CHART_TITLE = '债券基金分析'
TOP_N = 15

# 数据起点与信号参数
NAV_START_DATE = pd.Timestamp('2024-11-01')   # 在线净值序列起点(含信号窗口预热)
SIGNAL_START_DATE = pd.Timestamp('2025-01-01')  # 图表展示起点
PERIOD_SWITCH = [('daily', '日线'), ('weekly', '周线'), ('monthly', '月线')]

MAX_WORKERS = 16         # akshare 并发线程数
RETRY_TIMES = 2          # 单只基金请求重试次数
_AK_LOCK = threading.Lock()   # akshare(py_mini_racer) 非线程安全，回退时串行

# 平滑周线偏离信号参数
SMOOTH_WINDOW = 5        # 移动平均平滑窗口(交易日)
WEEK_FREQ = 'W-FRI'      # 周线聚合频率(每周最后一个交易日)
SIGNAL_WEEKS = 3         # 连续偏离周数
SIGNAL_MIN_DEVIATION = 2.0  # 触发阈值：偏离值(百分点) ≥ 2%
SIGNAL_LOOKBACK_DAYS = 365  # 触发时间统计窗口：最近一年
COLORS = [
    '#1F77B4', '#FF7F0E', '#2CA02C', '#D62728', '#9467BD',
    '#8C564B', '#E377C2', '#7F7F7F', '#BCBD22', '#17BECF',
    '#3366CC', '#DC3912', '#109618', '#990099', '#0099C6',
]

# ---- 511130(30年国债ETF博时)拐点归因参数 ----
LONGBOND_CODE = '511130'
LONGBOND_NAME = '30年国债ETF博时'
LONGBOND_CACHE = os.path.join(BASE_DIR, 'data_cache', 'etf_511130.pkl')
YIELD_CACHE = os.path.join(BASE_DIR, 'data_cache', 'yield_cn.pkl')
LONGBOND_MA_WINDOWS = (5, 20, 30)                 # 展示用均线
LONGBOND_CHART_RANGE = ['2025-12-01', '2026-04-30']  # 图表初始可视区间

# 在线净值本地缓存(避免重复抓取 5000+ 只基金)
NAV_CACHE = os.path.join(BASE_DIR, 'data_cache', 'navs_cache.pkl')
CACHE_MAX_AGE_HOURS = 18


# 511130 拐点归因事件（2026 年初长债拐点前后，已多源交叉验证）
# date: 事件发生日；category 决定标注颜色；desc 为归因说明；sources 为参考来源
LONGBOND_CATEGORY_COLORS = {
    '调整压力': '#2ca02c',   # 收益率上行 / 价格下跌
    '政策转向': '#d62728',   # 货币政策转宽 / 收益率下行
    '拐点确认': '#1f77b4',   # 均线金叉 / 趋势转折
    '资金面呵护': '#ff7f0e',  # 流动性投放 / 跨节呵护
    '通胀扰动': '#8c564b',   # 通胀预期回升 / 长端回调
}

LONGBOND_EVENTS = [
    {
        'date': '2026-01-07', 'category': '调整压力',
        'title': '开年调整见底：权益躁动 + 供给压力 + 赎回传言',
        'desc': '元旦后权益市场大涨（春季躁动）、债基赎回传言发酵，叠加 1 月关键期限国债发行规模较大、部分区域地方债超长期占比偏高，股债跷跷板与供给压力共振；2025 年全年 GDP 达 140 万亿元、同比增长 5.0%，基本面边际改善也约束债市。10 年期国债收益率一度升至 1.9019% 的阶段性高点，30 年期升至 2.3345%，511130 同日跌至 103.019 元阶段低点。',
        'sources': [
            'https://www.cs.com.cn/gppd/zqxw/202601/t20260112_6532769.html',
            'http://www.jjckb.cn/20260124/3cf8e8960b6b4d7ca289d6744084c04f/c.html',
            'https://finance.sina.com.cn/money/bond/2026-04-02/doc-inhtaeni7967738.shtml',
        ],
    },
    {
        'date': '2026-01-19', 'category': '政策转向',
        'title': '年内首次结构性"降息"落地 + MLF 放量续做',
        'desc': '1 月 15 日央行在国新办发布会推出八项结构性货币政策举措：自 1 月 19 日起下调再贷款、再贴现等各类结构性工具利率 25BP（1 年期再贷款利率由 1.5% 降至 1.25%），增加支农支小再贷款 5000 亿元、单设 1 万亿元民营企业再贷款额度，并明确"降准降息仍有空间"。当周央行放量续做 MLF、公开市场大额净投放，资金面转宽，10 年期国债收益率回落至 1.83% 附近，债市收回开年跌幅。',
        'sources': [
            'http://big5.www.gov.cn/gate/big5/www.gov.cn/lianbo/202601/content_7054851.htm',
            'https://www.gov.cn/zhengce/202601/content_7056655.htm',
            'https://finance.sina.com.cn/money/bond/2026-01-19/doc-inhhuziz8030215.shtml',
        ],
    },
    {
        'date': '2026-01-22', 'category': '拐点确认',
        'title': '均线金叉：MA5 上穿 MA20，趋势拐点确立',
        'desc': '1 月 21 日 511130 单日上涨 0.80% 至 104.708 元，30 年期国债收益率由 2.3351% 回落至 2.3026%；1 月 22 日 MA5 上穿 MA20（1/23 MA5 上穿 MA30、1/26 MA10 上穿 MA20、1/28 MA10 上穿 MA30），形成密集金叉。市场人士指出，本轮上涨并非博弈短期政策利率调整，而是中长期配置压力的集中释放，利率阶段性上行被视为加仓窗口，超长端呈现"抢跑式定价"。',
        'sources': [
            'https://www.cnstock.com/commonDetail/623156',
            'https://finance.sina.com.cn/money/bond/2026-01-26/doc-inhiqxex9403796.shtml',
        ],
    },
    {
        'date': '2026-02-04', 'category': '资金面呵护',
        'title': '8000 亿买断式逆回购 + 重启 14 天逆回购跨节',
        'desc': '2 月 3 日央行公告，2 月 4 日以固定数量、利率招标、多重价位中标方式开展 8000 亿元 3 个月买断式逆回购（加量续做）；2 月上旬重启 14 天期逆回购呵护春节前后流动性。春节前后风险资产波动加大、避险情绪升温，银行与保险配置盘表现强劲，长债供给顺利消化，10 年期国债收益率一度下破 1.80%（2/12 见 1.7893%），超长债补涨，511130 于 2 月 24 日修复至 105.711 元。',
        'sources': [
            'https://app.xinhuanet.com/news/article.html?articleId=55aec40007e47b3c9b20d8aface8a40a',
            'http://finance.cnr.cn/gstj/20260730/t20260730_527736909.shtml',
            'http://www.ce.cn/xwzx/gnsz/gdxw/202602/t20260225_2785466.shtml',
        ],
    },
    {
        'date': '2026-03-16', 'category': '通胀扰动',
        'title': '油价推升通胀预期，长端再度回调',
        'desc': '2 月末至 3 月初美伊冲突升级、霍尔木兹海峡通航受阻，避险情绪一度推动收益率回落；3 月中下旬油价上行推升输入型通胀预期，30 年期国债收益率回升至 2.39% 附近（3/16 达 2.3917%），511130 回落至 103.35 元。这说明年初拐点属于"超跌 + 政策 + 配置需求"共振的阶段性修复，而非单边趋势反转。',
        'sources': [
            'https://www.cls.cn/detail/2528778',
            'https://finance.sina.com.cn/wm/2026-07-09/doc-inihfpqu4261813.shtml',
        ],
    },
]


def safe_write_excel(df, path):
    """写Excel：先写临时文件，重试替换原文件；原文件被锁定时回退到同名_updated.xlsx。

    每次运行都会把最新数据写回原文件；若原文件被 Excel 占用，重试约60秒后写入
    回退文件，下次运行时 promote_fallback() 会自动把它合并回原文件。
    """
    tmp = path + '.tmp.xlsx'
    save_excel(df, tmp)
    for attempt in range(40):   # 最长重试约60秒，给用户留出关闭Excel的时间
        try:
            os.replace(tmp, path)
            return path
        except PermissionError:
            time.sleep(1.5)
    fallback = path.replace('.xlsx', '_updated.xlsx')
    try:
        os.replace(tmp, fallback)
    except OSError:
        fallback = tmp
    print(f'[警告] 原文件被占用，结果已写入 {fallback}；'
          f'请关闭 {path} 后重跑，将自动合入原文件。')
    return fallback


def promote_fallback():
    """若上次写入时原文件被占用留下了 _updated.xlsx，且它比原文件新，
    尝试把它合并回原文件并删除回退文件（下次运行入口处调用）。"""
    fallback = INPUT_CSV.replace('.xlsx', '_updated.xlsx')
    if not os.path.exists(fallback):
        return
    if os.path.exists(INPUT_CSV) and os.path.getmtime(fallback) <= os.path.getmtime(INPUT_CSV):
        try:
            os.remove(fallback)
        except OSError:
            pass
        return
    for _ in range(20):
        try:
            os.replace(fallback, INPUT_CSV)
            print(f'[合并] 已将回退文件合入 {INPUT_CSV}')
            return
        except PermissionError:
            time.sleep(1.5)
    print(f'[合并] 原文件仍被占用，保留回退文件 {fallback}；关闭后下次运行自动合入')


def input_path():
    """读取时优先取最新版本：原文件被锁时回退文件可能更新。"""
    fallback = INPUT_CSV.replace('.xlsx', '_updated.xlsx')
    if os.path.exists(fallback):
        if not os.path.exists(INPUT_CSV) or os.path.getmtime(fallback) > os.path.getmtime(INPUT_CSV):
            return fallback
    return INPUT_CSV


# 在线快照中可刷新的基础列（与债券类基金.xlsx 列对齐；基金类型为静态元数据，不覆盖）
BASE_COLS = ['基金简称', '日期', '单位净值', '累计净值', '日增长率',
             '近1周', '近1月', '近3月', '近6月', '近1年', '近2年', '近3年',
             '今年来', '成立来', '自定义', '手续费']


def fetch_bond_snapshot():
    """拉取债券型基金最新排行快照（含日期/单位净值/累计净值/周期收益/手续费）。

    每次运行都在线拉取，保证数据最新；失败时返回 None，由调用方沿用旧数据。
    """
    last_exc = None
    for attempt in range(RETRY_TIMES + 2):
        try:
            df = ak.fund_open_fund_rank_em(symbol='债券型')
            break
        except Exception as exc:
            last_exc = exc
            print(f'[快照] 第 {attempt + 1} 次获取失败：{type(exc).__name__}: {exc}')
            time.sleep(2 + attempt * 2)
    else:
        print(f'[快照] 在线获取失败，沿用CSV现有基础数据（最后错误：{last_exc}）')
        return None
    try:
        df = df.drop(columns=['序号'], errors='ignore').copy()
        df['基金代码'] = df['基金代码'].astype(str).str.zfill(6)
        if '日期' in df.columns:
            df['日期'] = pd.to_datetime(df['日期'], errors='coerce').dt.strftime('%Y-%m-%d')
        for col in BASE_COLS:
            if col in df.columns and col not in ('基金简称', '日期', '手续费'):
                df[col] = pd.to_numeric(df[col], errors='coerce')
        print(f'[快照] 在线获取债券型基金 {len(df)} 只')
        return df
    except Exception as exc:
        print(f'[快照] 解析失败，沿用CSV现有基础数据：{type(exc).__name__}: {exc}')
        return None


def _merge_snapshot(raw, snap):
    """用在线快照刷新 raw 的基础列；保留 基金类型 与信号列；追加快照中的新增基金。"""
    if snap is None or snap.empty:
        print('[快照] 在线快照不可用，沿用CSV现有基础数据')
        return raw
    snap = snap.copy()
    snap['基金代码'] = snap['基金代码'].astype(str).str.zfill(6)
    snap_idx = snap.set_index('基金代码')
    refreshed = 0
    for col in BASE_COLS:
        if col not in snap_idx.columns:
            continue
        mapped = raw['基金代码'].map(snap_idx[col])
        if col in raw.columns:
            before = raw[col]
            raw[col] = mapped.where(mapped.notna(), before)
            refreshed += int(mapped.notna().sum())
        else:
            raw[col] = mapped
    # 追加快照里有、CSV里还没有的新增基金（基金类型默认债券型，信号列随后计算）
    new_mask = ~snap['基金代码'].isin(raw['基金代码'])
    if new_mask.any():
        add = snap.loc[new_mask].copy()
        add['基金类型'] = '债券型'
        for col in raw.columns:
            if col not in add.columns:
                add[col] = pd.NA
        add = add[raw.columns]
        raw = pd.concat([raw, add], ignore_index=True)
        print(f'[快照] 新增 {int(new_mask.sum())} 只基金')
    print(f'[快照] 已刷新 {refreshed} 个基础字段（在线快照 {len(snap)} 只；CSV 现 {len(raw)} 行）')
    return raw


def load_and_select():
    """按最新单位净值相对全部债券基金均值的偏离率筛选正向偏离前15只。"""
    df = pd.read_excel(input_path(), dtype={'基金代码': str})
    required = {'基金代码', '基金简称', '日期', '单位净值', '累计净值'}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f'输入文件缺少字段: {sorted(missing)}')

    df['基金代码'] = df['基金代码'].str.zfill(6)
    df['日期'] = pd.to_datetime(df['日期'], errors='coerce')
    for column in ('单位净值', '累计净值'):
        df[column] = pd.to_numeric(df[column], errors='coerce')
    df = df.dropna(subset=['单位净值'])
    df = df[df['单位净值'] > 0].copy()

    abnormal = df['累计净值'].gt(0) & df['单位净值'].gt(df['累计净值'] * 2)
    for _, row in df[abnormal].iterrows():
        print(f'[剔除异常] {row["基金代码"]} {row["基金简称"]}: '
              f'单位净值{row["单位净值"]}，累计净值{row["累计净值"]}')
    df = df[~abnormal]

    peer_nav_mean = df['单位净值'].mean()
    df['偏离率'] = (df['单位净值'] - peer_nav_mean) / peer_nav_mean * 100
    selected = (df[df['偏离率'] > 0].nlargest(TOP_N, '偏离率')
                .copy().reset_index(drop=True))
    selected['color'] = COLORS
    print(f'有效样本 {len(df)} 只；最新单位净值均值 {peer_nav_mean:.4f}；筛选前 {len(selected)} 只')
    return selected, len(df), peer_nav_mean


def _fetch_nav_pingzhong(code):
    """直接解析天天基金 pingzhongdata JS(与 akshare 同源)，纯 HTTP、线程安全。"""
    url = f'https://fund.eastmoney.com/pingzhongdata/{code}.js'
    resp = requests.get(url, headers={
        'User-Agent': 'Mozilla/5.0', 'Referer': 'https://fund.eastmoney.com/'
    }, timeout=20)
    resp.raise_for_status()
    match = re.search(r'Data_netWorthTrend\s*=\s*(\[.*?\]);', resp.text, re.S)
    if not match:
        raise ValueError('未找到净值数据')
    records = json.loads(match.group(1))
    if not records:
        raise ValueError('净值数据为空')
    frame = pd.DataFrame(records)
    frame['date'] = (pd.to_datetime(frame['x'], unit='ms', utc=True)
                     .dt.tz_convert('Asia/Shanghai').dt.tz_localize(None).dt.normalize())
    frame['unit_nav'] = pd.to_numeric(frame['y'], errors='coerce')
    return frame[['date', 'unit_nav']]


def _normalize_nav(df):
    """统一列名为 date/unit_nav，过滤无效值并截取 NAV_START_DATE 之后。"""
    if df is None or df.empty:
        raise ValueError('接口返回空数据')
    if '净值日期' in df.columns:
        df = df.rename(columns={'净值日期': 'date', '单位净值': 'unit_nav'})
    df = df[['date', 'unit_nav']].copy()
    df['date'] = pd.to_datetime(df['date'], errors='coerce')
    df['unit_nav'] = pd.to_numeric(df['unit_nav'], errors='coerce')
    df = df.dropna()
    df = df[(df['unit_nav'] > 0) & (df['date'] >= NAV_START_DATE)]
    df = df.sort_values('date').drop_duplicates('date')
    if df.empty:
        raise ValueError('窗口内无有效净值')
    return df.reset_index(drop=True)


def fetch_nav_akshare(code):
    """在线获取单只基金日频单位净值(不落盘缓存)。

    主路径：直接解析天天基金 pingzhongdata JS(与 akshare 同源，纯 HTTP，可并发)。
    回退：akshare 接口(py_mini_racer 非线程安全，用全局锁串行调用)。
    """
    last_exc = None
    for _ in range(RETRY_TIMES):
        try:
            return _normalize_nav(_fetch_nav_pingzhong(code))
        except Exception as exc:  # 网络抖动/接口变更，重试
            last_exc = exc
            time.sleep(0.3)
    try:
        with _AK_LOCK:
            return _normalize_nav(ak.fund_open_fund_info_em(symbol=code, indicator='单位净值走势'))
    except Exception:
        raise last_exc


def load_nav_cache(allow_stale=False):
    """加载本地净值缓存；默认缓存超过 CACHE_MAX_AGE_HOURS 返回空字典。

    allow_stale=True 时忽略时效，仅用于在线拉取失败后的回退。
    """
    if not os.path.exists(NAV_CACHE):
        return {}
    age_h = (time.time() - os.path.getmtime(NAV_CACHE)) / 3600.0
    if not allow_stale and age_h > CACHE_MAX_AGE_HOURS:
        print(f'[缓存] 缓存已过期({age_h:.1f}h>{CACHE_MAX_AGE_HOURS}h)，重新在线拉取')
        return {}
    try:
        cached = pd.read_pickle(NAV_CACHE)
        tag = '加载(作回退)' if allow_stale else '命中'
        print(f'[缓存] {tag}本地净值缓存 {len(cached)} 只(龄 {age_h:.1f}h)')
        return cached
    except Exception as exc:
        print(f'[缓存] 读取失败，忽略: {exc}')
        return {}


def save_nav_cache(navs):
    os.makedirs(os.path.dirname(NAV_CACHE), exist_ok=True)
    try:
        pd.to_pickle(dict(navs), NAV_CACHE)
        print(f'[缓存] 已写入 {len(navs)} 只基金净值 -> {NAV_CACHE}')
    except Exception as exc:
        print(f'[缓存] 写入失败，忽略: {exc}')


def fetch_all_navs(codes, force_refresh=True):
    """并发在线拉取全部基金净值序列，返回 ({code: DataFrame}, 失败代码集合)。

    默认 force_refresh=True：每次运行都强制在线刷新全部基金，保证数据最新；
    本地缓存仅在单只基金在线拉取失败时作为回退。拉取后回写缓存。
    """
    cache = load_nav_cache(allow_stale=force_refresh)
    navs = {}
    failed = set()
    if force_refresh:
        missed = list(codes)
        print(f'[在线数据] 强制刷新：共 {len(codes)} 只全部在线拉取'
              f'（本地缓存仅作失败回退，含 {len(cache)} 只）')
    else:
        navs = {code: cache[code] for code in codes if code in cache and cache[code] is not None}
        missed = [code for code in codes if code not in navs]
        print(f'[在线数据] 共需 {len(codes)} 只；缓存命中 {len(navs)} 只；待在线拉取 {len(missed)} 只')
    fallback_count = 0
    if missed:
        print(f'[在线数据] akshare 并发拉取(线程 {MAX_WORKERS})...')
        with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            futures = {executor.submit(fetch_nav_akshare, code): code for code in missed}
            for index, future in enumerate(concurrent.futures.as_completed(futures), 1):
                code = futures[future]
                try:
                    navs[code] = future.result()
                except Exception:
                    if force_refresh and code in cache and cache[code] is not None:
                        navs[code] = cache[code]   # 在线失败，回退到本地缓存
                        fallback_count += 1
                    else:
                        failed.add(code)
                if index % 500 == 0 or index == len(missed):
                    print(f'  [进度] {index}/{len(missed)}，成功 {len(navs)}，失败 {len(failed)}')
        save_nav_cache(navs)
    extra = f'；缓存回退 {fallback_count} 只' if fallback_count else ''
    print(f'[在线数据] 成功 {len(navs)} 只；失败/无数据 {len(failed)} 只{extra}')
    return navs, failed


def build_industry_mean(navs):
    """全部债券基金等权行业均值曲线(每只基金以窗口内首个净值重定基为0)。"""
    frames = []
    for code, df in navs.items():
        s = df.set_index('date')['unit_nav'].astype(float)
        rebased = (s / s.iloc[0] - 1.0) * 100.0   # 累计收益率(%)
        frames.append(rebased.rename(code))
    if not frames:
        return pd.Series(dtype=float)
    matrix = pd.concat(frames, axis=1).sort_index()
    return matrix.mean(axis=1, skipna=True)       # 每个交易日的等权行业均值(%)


def build_return_frame(nav_df, industry_mean):
    """把单只基金净值与行业均值对齐成 (date, fund_return, peer_return) 累计收益率(%)。

    基金与行业均值都以该基金窗口内首个净值日为共同基准，保证 spread 起点为0。
    """
    s = nav_df.set_index('date')['unit_nav'].astype(float)
    fund_ret = (s / s.iloc[0] - 1.0) * 100.0
    anchor = fund_ret.index[0]
    peer_level = industry_mean.reindex(fund_ret.index)
    base_series = industry_mean.reindex([anchor])
    base_val = (float(base_series.iloc[0])
                if not base_series.empty and pd.notna(base_series.iloc[0]) else float('nan'))
    peer_ret = peer_level - base_val
    out = pd.DataFrame({
        'date': fund_ret.index,
        'fund_return': fund_ret.values,
        'peer_return': peer_ret.values,
    })
    return out.dropna().reset_index(drop=True)


def smooth_weekly(series, window=SMOOTH_WINDOW):
    """日频序列 -> 移动平均平滑 -> 周线(取每周最后一个值)。"""
    smoothed = series.rolling(window, min_periods=max(2, window // 2)).mean()
    return smoothed.resample(WEEK_FREQ).last().dropna()


def detect_signal(fund_weekly, peer_weekly, window_start):
    """检测连续 SIGNAL_WEEKS 周正向偏离，且偏离值 ≥ SIGNAL_MIN_DEVIATION。

    fund_weekly / peer_weekly: 已平滑的周线 Series（按日期升序）。
    window_start: 触发时间统计窗口起点（最近一年），只在该起点之后寻找首次触发。
    触发条件：连续3周 spread = 基金 − 行业均值 均 ≥ 2.0pp（正向偏离且达到阈值）。
    返回 (首次触发日, 触发时的偏离值pp) 或 (None, None)。
    方向约定：spread > 0 表示基金高于行业均值（正向），不取反；负向偏离不触发。
    """
    spread = (fund_weekly - peer_weekly).dropna()
    spread = spread[spread.index >= window_start]
    if len(spread) < SIGNAL_WEEKS:
        return None, None
    values = spread.values
    dates = spread.index
    for i in range(SIGNAL_WEEKS - 1, len(values)):
        window_vals = values[i - SIGNAL_WEEKS + 1:i + 1]
        if all(v >= SIGNAL_MIN_DEVIATION for v in window_vals):
            return dates[i], float(values[i])
    return None, None


def update_deviation_signal():
    """遍历每只债券基金，在线计算平滑周线偏离信号，写入CSV末尾两列。

    数据来源：akshare 在线日频单位净值（不落盘缓存），行业均值取全部债券基金的等权净值曲线。
    算法：净值走势 -> 5日移动平均平滑 -> 周线 -> 连续3周 spread>0(基金高于行业均值) 触发，
    记录首次触发周与触发时偏离值。统计窗口为最近一年；
    新增列：“偏离时间”“偏离触发偏离值(%)”。
    返回 (触发基金DataFrame, 净值字典, 行业均值Series, 代码->简称映射)。
    """
    raw = pd.read_excel(input_path(), dtype=str)
    # 移除旧字段，最终只保留本次算法生成的两列
    raw = raw.drop(columns=['超越时间', '偏离信号触发', '当前偏离比例',
                            '偏离时间', '偏离触发偏离值(%)', '当前偏离值'], errors='ignore')
    raw['基金代码'] = raw['基金代码'].str.zfill(6)
    # —— 每次运行都刷新基础列：日期/单位净值/累计净值/周期收益等来自在线快照 ——
    raw = _merge_snapshot(raw, fetch_bond_snapshot())
    code_to_name = dict(zip(raw['基金代码'], raw['基金简称']))
    unit = pd.to_numeric(raw['单位净值'], errors='coerce')
    accumulated = pd.to_numeric(raw['累计净值'], errors='coerce')
    abnormal = accumulated.gt(0) & unit.gt(accumulated * 2)
    codes = raw.loc[~abnormal, '基金代码'].dropna().unique().tolist()

    navs, failed = fetch_all_navs(codes)
    industry_mean = build_industry_mean(navs)
    if navs:
        latest_date = max(df['date'].max() for df in navs.values())
    else:
        latest_date = pd.to_datetime(raw['日期'], errors='coerce').max()
    window_start = latest_date - pd.Timedelta(days=SIGNAL_LOOKBACK_DAYS)
    trigger_map = {}   # code -> (触发日期str, 触发偏离pp)
    current_map = {}   # code -> 最新一周的均线偏离pp
    for code, nav_df in navs.items():
        history = build_return_frame(nav_df, industry_mean)
        if history.empty:
            continue
        fund_weekly = smooth_weekly(history.set_index('date')['fund_return'])
        peer_weekly = smooth_weekly(history.set_index('date')['peer_return'])
        if fund_weekly.empty or peer_weekly.empty:
            continue
        current_map[code] = float(fund_weekly.iloc[-1] - peer_weekly.iloc[-1])
        trigger_date, dev_value = detect_signal(fund_weekly, peer_weekly, window_start)
        if trigger_date is not None:
            trigger_map[code] = (pd.Timestamp(trigger_date).strftime('%Y-%m-%d'), dev_value)

    def time_text(code, is_abnormal):
        if is_abnormal:
            return '数据异常'
        if code in trigger_map:
            return trigger_map[code][0]
        if code in failed or code not in navs:
            return '无数据'
        return '未触发'

    def dev_text(code, is_abnormal):
        if is_abnormal or code not in trigger_map:
            return ''
        return round(trigger_map[code][1], 2)

    def current_text(code, is_abnormal):
        # 仅已触发的基金计算当前偏离值
        if is_abnormal or code not in trigger_map:
            return ''
        if code not in current_map:
            return ''
        return round(current_map[code], 2)

    raw['偏离时间'] = [time_text(code, flag)
                      for code, flag in zip(raw['基金代码'], abnormal)]
    raw['偏离触发偏离值(%)'] = [dev_text(code, flag)
                             for code, flag in zip(raw['基金代码'], abnormal)]
    raw['当前偏离值'] = [current_text(code, flag)
                       for code, flag in zip(raw['基金代码'], abnormal)]
    safe_write_excel(raw, INPUT_CSV)
    triggered_count = raw['偏离时间'].str.fullmatch(r'\d{4}-\d{2}-\d{2}').sum()
    print(f'[偏离信号] 已写入 {len(raw)} 行；触发 {triggered_count} 只；'
          f'未触发 {(raw["偏离时间"] == "未触发").sum()} 只；'
          f'无数据 {(raw["偏离时间"] == "无数据").sum()} 只')

    triggered = raw[raw['偏离时间'].str.fullmatch(r'\d{4}-\d{2}-\d{2}')].copy()
    if not triggered.empty:
        triggered['方向'] = 'up'
        triggered['触发偏离pp'] = pd.to_numeric(triggered['偏离触发偏离值(%)'], errors='coerce')
        triggered = triggered.sort_values(['偏离时间', '触发偏离pp'],
                                          ascending=[False, False]).reset_index(drop=True)
    return triggered, navs, industry_mean, code_to_name


def _load_pickle(path):
    """读取本地 pickle 缓存；文件不存在或损坏时返回 None。"""
    if not os.path.exists(path):
        return None
    try:
        return pd.read_pickle(path)
    except Exception:
        return None


def _cache_fresh(path):
    """缓存文件是否在有效期内。"""
    if not os.path.exists(path):
        return False
    return (time.time() - os.path.getmtime(path)) / 3600 < CACHE_MAX_AGE_HOURS


def _normalize_etf(df):
    """统一为 date/close 两列的 DataFrame（兼容以日期为索引的旧缓存）。"""
    frame = df.copy()
    if 'date' not in frame.columns:
        frame = frame.reset_index().rename(columns={'index': 'date'})
    frame['date'] = pd.to_datetime(frame['date'])
    return frame[['date', 'close']].sort_values('date').reset_index(drop=True)


def fetch_longbond_etf(start=NAV_START_DATE):
    """拉取 511130 日线收盘价(东方财富)，带重试与本地缓存；失败时回退到旧缓存。"""
    # 每次运行都在线拉取最新行情；仅在在线失败时回退到本地缓存
    url = 'https://push2his.eastmoney.com/api/qt/stock/kline/get'
    params = {
        'secid': '1.' + LONGBOND_CODE, 'fields1': 'f1,f2,f3,f4,f5,f6',
        'fields2': 'f51,f52,f53,f54,f55,f56,f57,f58', 'klt': '101', 'fqt': '0',
        'beg': start.strftime('%Y%m%d'), 'end': '20500101',
    }
    headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                             'AppleWebKit/537.36 (KHTML, like Gecko) '
                             'Chrome/120.0.0.0 Safari/537.36'}
    for attempt in range(RETRY_TIMES + 3):
        try:
            session = requests.Session()
            session.trust_env = False   # 避开系统代理导致的连接重置
            data = session.get(url, params=params, headers=headers, timeout=30).json()['data']
            rows = [line.split(',') for line in data['klines']]
            df = pd.DataFrame(rows, columns=['date', 'open', 'close', 'high', 'low',
                                             'volume', 'amount', 'amplitude'])
            df['date'] = pd.to_datetime(df['date'])
            df['close'] = df['close'].astype(float)
            df = df[['date', 'close']].sort_values('date').reset_index(drop=True)
            df.to_pickle(LONGBOND_CACHE)
            print(f'[511130] 在线获取 {len(df)} 条；名称 {data.get("name", LONGBOND_NAME)}')
            return df
        except Exception as exc:
            print(f'[511130] 第 {attempt + 1} 次获取失败：{type(exc).__name__}')
            time.sleep(2 + attempt * 2)
    cached = _load_pickle(LONGBOND_CACHE)
    if cached is not None and not cached.empty:
        print('[511130] 在线获取失败，使用旧缓存')
        return _normalize_etf(cached)
    raise RuntimeError('511130 行情获取失败且无本地缓存')


def fetch_cn_yield(start=NAV_START_DATE):
    """拉取中国 10 年 / 30 年国债到期收益率(中债口径)，带重试与本地缓存。"""
    # 每次运行都在线拉取最新收益率；仅在在线失败时回退到本地缓存
    cols = ['中国国债收益率10年', '中国国债收益率30年']
    for attempt in range(RETRY_TIMES + 3):
        try:
            raw = ak.bond_zh_us_rate(start_date=start.strftime('%Y%m%d'))
            df = raw[['日期'] + cols].copy()
            df['日期'] = pd.to_datetime(df['日期'])
            df = df.dropna(subset=['中国国债收益率10年']).sort_values('日期')
            df = df.rename(columns={'中国国债收益率10年': 'y10',
                                    '中国国债收益率30年': 'y30'})
            df = df.reset_index(drop=True)
            df.to_pickle(YIELD_CACHE)
            print(f'[收益率] 在线获取 {len(df)} 条')
            return df
        except Exception as exc:
            print(f'[收益率] 第 {attempt + 1} 次获取失败：{type(exc).__name__}')
            time.sleep(2 + attempt * 2)
    cached = _load_pickle(YIELD_CACHE)
    if cached is not None and not cached.empty:
        print('[收益率] 在线获取失败，使用旧缓存')
        return cached
    return None


def build_longbond_data(etf, yld):
    """构造 511130 拐点归因页的图表数据(JSON 可序列化)。"""
    frame = etf.copy()
    frame['date'] = pd.to_datetime(frame['date'])
    frame = frame.dropna(subset=['close']).sort_values('date').set_index('date')
    close = frame['close'].astype(float)
    mas = {w: close.rolling(w, min_periods=w).mean() for w in LONGBOND_MA_WINDOWS}
    if yld is not None and not yld.empty:
        y = yld.copy()
        y['日期'] = pd.to_datetime(y['日期'])
        y = y.set_index('日期').sort_index().reindex(close.index).ffill()
        y10 = [None if pd.isna(v) else round(float(v), 4) for v in y['y10']]
        y30 = [None if pd.isna(v) else round(float(v), 4) for v in y['y30']]
    else:
        y = None
        y10 = [None] * len(close)
        y30 = [None] * len(close)
    events = []
    for ev in LONGBOND_EVENTS:
        before = close.index[close.index <= pd.Timestamp(ev['date'])]
        mk = before[-1] if len(before) else close.index[0]
        item = {
            **ev,
            'color': LONGBOND_CATEGORY_COLORS.get(ev['category'], '#333333'),
            'marker_date': mk.strftime('%Y-%m-%d'),
            'close': round(float(close.loc[mk]), 3),
            'y10': None,
            'y30': None,
        }
        if y is not None:
            for col in ('y10', 'y30'):
                val = y.loc[mk, col]
                item[col] = None if pd.isna(val) else round(float(val), 4)
        events.append(item)
    return {
        'x': close.index.strftime('%Y-%m-%d').tolist(),
        'close': [round(float(v), 4) for v in close],
        'ma5': [None if pd.isna(v) else round(float(v), 4) for v in mas[5]],
        'ma20': [None if pd.isna(v) else round(float(v), 4) for v in mas[20]],
        'ma30': [None if pd.isna(v) else round(float(v), 4) for v in mas[30]],
        'y10': y10,
        'y30': y30,
        'range': LONGBOND_CHART_RANGE,
        'events': events,
    }


def build_longbond_cards_html(events):
    """生成 511130 事件归因卡片列表 HTML（编号与图中标记对应）。"""
    if not events:
        return '<p class="hint">暂无事件归因数据。</p>'
    marks = ['①', '②', '③', '④', '⑤', '⑥', '⑦']
    cards = []
    for i, ev in enumerate(events):
        color = ev.get('color', '#333333')
        sources_html = ''.join(
            f'&nbsp;<a href="{s}" target="_blank" rel="noopener" '
            f'style="color:#1E88E5;font-size:12px;">来源{j}</a>'
            for j, s in enumerate(ev.get('sources', []), 1)
        )
        price = f'当日收盘 <b>{ev["close"]:.3f}</b> 元'
        if ev.get('y10') is not None:
            price += f'；10Y 国债 <b>{ev["y10"]:.4f}%</b>'
        if ev.get('y30') is not None:
            price += f'；30Y 国债 <b>{ev["y30"]:.4f}%</b>'
        cards.append(
            f'<div class="event-card" style="border-left:4px solid {color};">'
            f'<div class="event-head"><span class="event-idx" style="background:{color};">{marks[i]}</span>'
            f'<span class="event-title">{ev["title"]}</span>'
            f'<span class="event-cat" style="color:{color};">{ev["category"]}</span>'
            f'<span class="event-date">{ev["date"]}</span></div>'
            f'<div class="event-desc">{ev["desc"]}</div>'
            f'<div class="event-foot">{price}{sources_html}</div>'
            '</div>'
        )
    return '\n'.join(cards)


def build_longbond_stats(etf, yld):
    """生成 511130 拐点页统计卡片 HTML（全部由图数据计算）。"""
    frame = etf.copy()
    frame['date'] = pd.to_datetime(frame['date'])
    frame = frame.dropna(subset=['close']).sort_values('date').set_index('date')
    close = frame['close'].astype(float)
    seg = close.loc['2025-06-01':]
    peak_date, peak_val = seg.idxmax(), float(seg.max())
    after = close[close.index >= peak_date]
    low_date, low_val = after.idxmin(), float(after.min())
    drawdown = (low_val / peak_val - 1) * 100
    ma5, ma20 = close.rolling(5).mean(), close.rolling(20).mean()
    # 拐点确认：MA5 上穿 MA20 且收盘价站上 MA20（过滤下跌途中的假金叉）
    cross = (ma5 > ma20) & (ma5.shift(1) <= ma20.shift(1)) & (close > ma20)
    cross_dates = cross[cross].index
    cross_dates = cross_dates[cross_dates > low_date]
    turn_date = cross_dates[0] if len(cross_dates) else low_date
    # 修复幅度统计窗口：拐点后 60 个自然日
    repair = close[(close.index >= turn_date) &
                   (close.index <= turn_date + pd.Timedelta(days=60))]
    repair_date, repair_val = repair.idxmax(), float(repair.max())
    repair_gain = (repair_val / low_val - 1) * 100
    y10_peak = y30_peak = '—'
    if yld is not None and not yld.empty:
        y = yld.copy()
        y['日期'] = pd.to_datetime(y['日期'])
        y = y.set_index('日期').sort_index()
        seg_y = y.loc['2026-01-01':'2026-03-31'].dropna(subset=['y10'])
        if not seg_y.empty:
            y10_peak = f'{seg_y["y10"].max():.2f}%'
            y30_peak = f'{seg_y["y30"].max():.2f}%'
    cards = [
        (f'{peak_val:.2f} 元', f'阶段高点（{peak_date:%Y-%m-%d}）'),
        (f'{low_val:.2f} 元', f'阶段低点（{low_date:%Y-%m-%d}）'),
        (f'{drawdown:.2f}%', '高点至低点回撤'),
        (f'{turn_date:%Y-%m-%d}', '拐点确认（MA5 上穿 MA20）'),
        (f'{repair_val:.2f} 元', f'修复高点（{repair_date:%Y-%m-%d}）'),
        (f'{repair_gain:+.2f}%', '低点至修复高点'),
    ]
    html = ''.join(
        f'<div class="stat-card"><div class="num" style="font-size:18px;">{v}</div>'
        f'<div class="lbl">{lbl}</div></div>'
        for v, lbl in cards
    )
    html += (f'<div class="stat-card"><div class="num" style="font-size:16px;">'
             f'10Y {y10_peak} / 30Y {y30_peak}</div>'
             f'<div class="lbl">2026Q1 国债收益率峰值（中债口径）</div></div>')
    return html


def resample_series(df, period):
    if period == 'daily' or df.empty:
        return df
    freq = 'W' if period == 'weekly' else 'ME'
    return (df.set_index('date')[['fund_return', 'peer_return']]
            .resample(freq).last().dropna().reset_index())


def build_period_data(selected, histories, period):
    items = []
    for _, fund in selected.iterrows():
        code = fund['基金代码']
        if code not in histories:
            continue
        df = resample_series(histories[code], period)
        items.append({
            'code': code, 'name': fund['基金简称'], 'color': fund['color'],
            'x': df['date'].dt.strftime('%Y-%m-%d').tolist(),
            'fund': [round(float(v), 4) for v in df['fund_return']],
            'peer': [round(float(v), 4) for v in df['peer_return']],
        })
    return items


def add_fund_traces(fig, fund, history):
    code, color = fund['基金代码'], fund['color']
    fig.add_trace(go.Scatter(
        x=history['date'], y=history['fund_return'], mode='lines',
        name=f'{fund["基金简称"]}（{code}）', legendgroup=code,
        line={'color': color, 'width': 1.9},
        hovertemplate='%{x|%Y-%m-%d}<br>累计收益率: %{y:.2f}%<extra>' + fund['基金简称'] + '</extra>',
    ))
    fig.add_trace(go.Scatter(
        x=history['date'], y=history['peer_return'], mode='lines',
        name=f'{fund["基金简称"]}行业均值', legendgroup=code, showlegend=False,
        line={'color': color, 'width': 1.3, 'dash': 'dash'},
        hovertemplate='%{x|%Y-%m-%d}<br>行业均值: %{y:.2f}%<extra>' + fund['基金简称'] + '</extra>',
    ))


def make_layout():
    return {
        'title': {'text': CHART_TITLE + '（2025年1月以来累计收益率）'},
        'xaxis': {'title': '时间', 'rangeslider': {'visible': True, 'thickness': 0.08}},
        'yaxis': {'title': '累计收益率（%）', 'side': 'left', 'autorange': True},
        'hovermode': 'x unified', 'template': 'plotly_white',
        'legend': {'orientation': 'h', 'yanchor': 'bottom', 'y': 1.02, 'x': 0, 'font': {'size': 11}},
        'margin': {'r': 45, 't': 120}, 'height': 720,
    }


def build_figure(selected, histories):
    fig = go.Figure()
    for _, fund in selected.iterrows():
        history = histories.get(fund['基金代码'])
        if history is not None and not history.empty:
            add_fund_traces(fig, fund, history)
    fig.update_layout(**make_layout())
    return fig


HTML_TEMPLATE = r'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>__TITLE__</title>
<style>
  body { font-family: "Microsoft YaHei", sans-serif; margin: 20px; color: #333; }
  .tabbar { border-bottom: 2px solid #1E88E5; margin-bottom: 14px; }
  .tabbtn { padding: 8px 22px; margin-right: 4px; cursor: pointer; font-family: inherit;
      font-size: 15px; border: 1px solid #ddd; border-bottom: none; border-radius: 6px 6px 0 0;
      background: #f4f7fb; color: #555; }
  .tabbtn.active { background: #1E88E5; color: #fff; font-weight: bold; border-color: #1E88E5; }
  .tabcontent { display: none; }
  .tabcontent.active { display: block; }
  #panel, #period-panel { padding: 10px 14px; border: 1px solid #ddd; border-radius: 8px;
      display: inline-block; background: #fafafa; margin: 0 10px 8px 0; vertical-align: top; }
  .pd-btn { padding: 4px 14px; margin-right: 6px; cursor: pointer; font-family: inherit;
      border: 1px solid #bbb; border-radius: 4px; background: #fff; color: #333; }
  .pd-btn.active { background: #1E88E5; border-color: #1E88E5; color: #fff; font-weight: bold; }
  .fund-cb { margin-right: 16px; font-weight: bold; cursor: pointer; white-space: nowrap;
      display: inline-block; line-height: 28px; }
  .hint { color: #888; font-size: 12px; margin: 6px 0; line-height: 1.6; }
  .signal-section { margin-top: 24px; }
  .signal-table { border-collapse: collapse; width: 100%; font-size: 13px; }
  .signal-table th, .signal-table td { border: 1px solid #e0e0e0; padding: 6px 10px; text-align: left; }
  .signal-table th { background: #f0f4f8; position: sticky; top: 0; }
  .signal-table tr:nth-child(even) { background: #fafafa; }
  .dir-up { color: #d62728; font-weight: bold; }
  .dir-down { color: #2ca02c; font-weight: bold; }
  .stat-card { display: inline-block; padding: 10px 18px; margin: 0 12px 10px 0;
      border: 1px solid #e0e0e0; border-radius: 8px; background: #fafbfc; min-width: 140px; }
  .stat-card .num { font-size: 24px; font-weight: bold; color: #1E88E5; }
  .stat-card .lbl { font-size: 12px; color: #888; margin-top: 2px; }
  .event-card { border: 1px solid #e3e8ef; border-radius: 6px; padding: 10px 14px; margin: 0 0 12px 0; background: #fafbfc; }
  .event-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .event-idx { display: inline-block; width: 24px; height: 24px; line-height: 24px; text-align: center;
      border-radius: 50%; color: #fff; font-size: 15px; font-weight: bold; }
  .event-title { font-weight: bold; font-size: 15px; }
  .event-cat { font-size: 12px; font-weight: bold; }
  .event-date { font-size: 12px; color: #888; margin-left: auto; }
  .event-desc { font-size: 13px; color: #444; line-height: 1.7; margin: 8px 0; }
  .event-foot { font-size: 12px; color: #666; }
  .reason-list { margin: 6px 0 0 22px; padding: 0; font-size: 13.5px; line-height: 1.9; color: #444; }
  .reason-list li { margin-bottom: 6px; }
  .reason-list b { color: #1E88E5; }
</style>
</head>
<body>
<h3>__TITLE__</h3>
<div class="tabbar">
  <button class="tabbtn active" data-tab="tab1">走势与偏离信号</button>
  <button class="tabbtn" data-tab="tab2">511130 长债拐点归因</button>
</div>

<div id="tab1" class="tabcontent active">
<div id="panel">
  <span style="margin-right:14px;color:#666;">勾选债券基金:</span>
  <button id="sel-all-btn" class="pd-btn" style="margin-right:14px;">全选</button>
  __PANEL__
</div>
<div id="period-panel"><span style="margin-right:10px;color:#666;">时间粒度:</span>__PERIOD_BTNS__</div>
<div class="hint">实线为基金2025年1月以来累计收益率，同色虚线为全部债券基金等权计算的行业均值曲线；每个勾选项同时控制两条线。</div>
__CHART_DIV__
<div class="signal-section">
  <h4>偏离信号触发列表</h4>
  <div class="hint">信号规则：akshare 在线获取每只基金日频净值，全部债券基金等权重定基后取均值作为“行业均值”。基金与行业均值统一换算为累计收益率，先做5日移动平均平滑，再聚合为周线。spread = 基金平滑周线 − 行业均值平滑周线（百分点）。当连续3周 spread 均 ≥ 2%（基金高于行业均值且达到阈值）时触发，取第3周为该基金首次触发时间；统计窗口为最近一年。仅记录正向偏离，下表按偏离时间倒序。</div>
  __SIGNAL_TABLE__
</div>
</div>

<div id="tab2" class="tabcontent">
<h4 style="margin:4px 0 8px;">511130（30年国债ETF博时）2026 年初拐点归因</h4>
<div class="hint">标的说明：511130 跟踪上证 30 年期国债指数，组合久期约 17–19 年，30 年国债收益率每下行 1BP，净值约上涨 0.17%–0.19%，是观察长债价格与预期最敏感的场内工具。2025-06-20 见顶 113.00 元后长债进入调整，2026-01-07 见底 103.02 元（同日 10 年期国债收益率升至 1.9019% 的阶段性高点）；1 月下旬 MA5/MA10 先后上穿 MA20/MA30，拐点确认；2 月修复至 105.71 元。</div>
<div id="lb-stats">__LONGBOND_STATS__</div>
<div id="lbChart" style="width:100%;height:620px;"></div>
<div class="hint">左轴：511130 收盘价（元）与 MA5/MA20/MA30；右轴：中国 10 年 / 30 年国债到期收益率（%），收益率下行对应债券价格上涨。竖线与编号对应下方事件卡片；图表初始显示 2025-12 至 2026-04，可拖动滑块或滚轮缩放查看全区间。</div>
<div class="signal-section">
  <h4>拐点前后的关键政策与事件</h4>
  __LONGBOND_CARDS__
</div>
<div class="signal-section">
  <h4>为什么会在今年年初出现拐点</h4>
  <ol class="reason-list">
    <li><b>连续超跌后的赔率修复：</b>2025-06-20 至 2026-01-07，511130 自 113.00 元跌至 103.02 元（约 -8.8%），30 年国债收益率由 1.9% 附近升至 2.33%；利率阶段性上行反而被配置盘视为加仓窗口。</li>
    <li><b>货币政策转向：</b>1 月 15 日央行推出八项结构性货币举措，1 月 19 日起下调再贷款、再贴现利率 25BP（1 年期再贷款 1.5%→1.25%），新增支农支小再贷款 5000 亿元、民营企业再贷款 1 万亿元额度，年内首次"结构性降息"落地，重新锚定宽松预期。</li>
    <li><b>资金面呵护：</b>1 月下旬 MLF 放量续做、公开市场大额净投放；2 月初重启 14 天逆回购并开展 8000 亿元 3 个月买断式逆回购，跨节流动性无忧。</li>
    <li><b>供需与配置盘：</b>1 月关键期限国债与超长期地方债集中发行是本轮下跌的直接压力；供给环比缩减、权益高位回调后，银行、保险等配置盘"抢跑式定价"，优质资产欠配逻辑回归。</li>
    <li><b>数据印证：</b>10 年期国债收益率 1 月 7 日见顶 1.9019% 后降至 2 月 10 日 1.8094%（-9.3BP）；30 年期由 1 月 19 日 2.3417% 降至 2.2470%（-9.5BP）；511130 同期自 103.02 元修复至 105.71 元（+2.6%）。</li>
    <li><b>拐点性质：</b>属于"超跌 + 政策 + 配置需求"共振的阶段性修复，而非趋势反转——3 月中旬油价推升通胀预期后，30 年国债收益率回升至 2.39%，ETF 回落至 103.35 元。</li>
  </ol>
</div>
</div>

<script>
const CHART_DATA = __DATA_JSON__;
const LONGBOND = __LONGBOND_JSON__;
let currentPeriod = '__DEFAULT_PERIOD__';
const gd = document.getElementById('indexChart');

function makeLayout() {
    return {
        title: { text: '__TITLE__（2025年1月以来累计收益率）' },
        xaxis: { title: '时间', rangeslider: { visible: true, thickness: 0.08 } },
        yaxis: { title: '累计收益率（%）', side: 'left', autorange: true },
        hovermode: 'x unified', template: 'plotly_white',
        legend: { orientation: 'h', yanchor: 'bottom', y: 1.02, x: 0, font: { size: 11 } },
        margin: { r: 45, t: 120 }, height: 720
    };
}

function checkedMap() {
    const result = {};
    document.querySelectorAll('.fund-cb input').forEach(function (box) {
        result[box.dataset.code] = box.checked;
    });
    return result;
}

function tracesFor(period) {
    const checked = checkedMap();
    const traces = [];
    CHART_DATA[period].forEach(function (item) {
        if (!checked[item.code]) return;
        traces.push({
            x: item.x, y: item.fund, type: 'scatter', mode: 'lines',
            name: item.name + '（' + item.code + '）', legendgroup: item.code,
            line: { color: item.color, width: 1.9 },
            hovertemplate: '%{x}<br>累计收益率: %{y:.2f}%<extra>' + item.name + '</extra>'
        });
        traces.push({
            x: item.x, y: item.peer, type: 'scatter', mode: 'lines',
            name: item.name + '行业均值', legendgroup: item.code, showlegend: false,
            line: { color: item.color, width: 1.3, dash: 'dash' },
            hovertemplate: '%{x}<br>行业均值: %{y:.2f}%<extra>' + item.name + '</extra>'
        });
    });
    return traces;
}

function syncAllButton() {
    const boxes = Array.from(document.querySelectorAll('.fund-cb input'));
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

document.querySelectorAll('.fund-cb input').forEach(function (box) { box.addEventListener('change', render); });
document.querySelectorAll('#period-panel .pd-btn').forEach(function (button) {
    button.addEventListener('click', function () { currentPeriod = button.dataset.p; render(); });
});
document.getElementById('sel-all-btn').addEventListener('click', function () {
    const boxes = Array.from(document.querySelectorAll('.fund-cb input'));
    const allChecked = boxes.every(function (box) { return box.checked; });
    boxes.forEach(function (box) { box.checked = !allChecked; });
    render();
});
render();

/* ---------------- 511130 拐点归因页 ---------------- */
let lbBuilt = false;
const LB_MARKS = ['①', '②', '③', '④', '⑤', '⑥', '⑦'];
function lbTraces() {
    const d = LONGBOND;
    return [
        { x: d.x, y: d.close, type: 'scatter', mode: 'lines', name: '511130 收盘价',
          line: { color: '#1f77b4', width: 2.4 },
          hovertemplate: '%{x}<br>收盘价: %{y:.3f} 元<extra></extra>' },
        { x: d.x, y: d.ma5, type: 'scatter', mode: 'lines', name: 'MA5',
          line: { color: '#9ecae1', width: 1, dash: 'dot' }, hoverinfo: 'skip' },
        { x: d.x, y: d.ma20, type: 'scatter', mode: 'lines', name: 'MA20',
          line: { color: '#6baed6', width: 1.1, dash: 'dot' }, hoverinfo: 'skip' },
        { x: d.x, y: d.ma30, type: 'scatter', mode: 'lines', name: 'MA30',
          line: { color: '#2171b5', width: 1.1, dash: 'dot' }, hoverinfo: 'skip' },
        { x: d.x, y: d.y30, type: 'scatter', mode: 'lines', name: '30年国债收益率',
          yaxis: 'y2', line: { color: '#d62728', width: 1.5, dash: 'dash' },
          hovertemplate: '%{x}<br>30Y 收益率: %{y:.4f}%<extra></extra>' },
        { x: d.x, y: d.y10, type: 'scatter', mode: 'lines', name: '10年国债收益率',
          yaxis: 'y2', line: { color: '#ff7f0e', width: 1.3, dash: 'dash' },
          hovertemplate: '%{x}<br>10Y 收益率: %{y:.4f}%<extra></extra>' }
    ];
}
function lbLayout() {
    const shapes = (LONGBOND.events || []).map(function (e) {
        return { type: 'line', xref: 'x', yref: 'paper',
                 x0: e.marker_date, x1: e.marker_date, y0: 0, y1: 1,
                 line: { color: e.color, width: 1.4, dash: 'dot' } };
    });
    const annotations = (LONGBOND.events || []).map(function (e, i) {
        const top = (i % 2 === 0);
        return { x: e.marker_date, y: top ? 1.015 : 0.985, xref: 'x', yref: 'paper',
                 text: LB_MARKS[i] || String(i + 1), showarrow: false,
                 xanchor: 'center', yanchor: top ? 'bottom' : 'top',
                 font: { size: 16, color: e.color },
                 bgcolor: 'rgba(255,255,255,0.9)', bordercolor: e.color,
                 borderwidth: 1, borderpad: 2 };
    });
    return {
        title: { text: '511130（30年国债ETF博时）价格 / 国债收益率与拐点事件' },
        xaxis: { title: '时间', type: 'date',
                 range: (LONGBOND.range || ['2025-12-01', '2026-04-30']),
                 rangeslider: { visible: true, thickness: 0.06 } },
        yaxis: { title: 'ETF 收盘价（元）', side: 'left', autorange: true },
        yaxis2: { title: '国债到期收益率（%）', overlaying: 'y', side: 'right',
                  autorange: true, showgrid: false },
        hovermode: 'x unified', template: 'plotly_white',
        legend: { orientation: 'h', yanchor: 'bottom', y: 1.02, x: 0, font: { size: 11 } },
        margin: { r: 60, t: 90, b: 70 }, height: 620,
        shapes: shapes, annotations: annotations
    };
}
function buildLbChart() {
    if (lbBuilt) return;
    if (typeof Plotly === 'undefined') { setTimeout(buildLbChart, 200); return; }
    const el = document.getElementById('lbChart');
    if (!el) return;
    Plotly.newPlot(el, lbTraces(), lbLayout(), { scrollZoom: true, displaylogo: false, responsive: true });
    lbBuilt = true;
}

/* 标签页切换 */
document.querySelectorAll('.tabbtn').forEach(function (btn) {
    btn.addEventListener('click', function () {
        const target = btn.dataset.tab;
        document.querySelectorAll('.tabbtn').forEach(function (b) { b.classList.toggle('active', b === btn); });
        document.querySelectorAll('.tabcontent').forEach(function (c) {
            c.classList.toggle('active', c.id === target);
        });
        if (target === 'tab1') { setTimeout(function () { Plotly.Plots.resize(gd); }, 0); }
        if (target === 'tab2') {
            buildLbChart();
            setTimeout(function () { Plotly.Plots.resize(document.getElementById('lbChart')); }, 0);
        }
    });
});
</script>
</body>
</html>'''


def build_signal_table(triggered, limit=100):
    """生成触发基金的HTML表格，按触发日期倒序，最多limit行。"""
    if triggered is None or triggered.empty:
        return '<p class="hint">当前没有触发偏离信号的基金。</p>'
    total = len(triggered)
    shown = triggered.head(limit)
    rows = []
    for _, row in shown.iterrows():
        direction = row.get('方向', '')
        dir_html = ('<span class="dir-up">↑ 向上</span>' if direction == 'up'
                    else '<span class="dir-down">↓ 向下</span>' if direction == 'down'
                    else direction)
        spread = row.get('触发偏离pp', '')
        spread_text = f'{spread:+.2f}' if isinstance(spread, (int, float)) else str(spread)
        rows.append(
            '<tr>'
            f'<td>{dir_html}</td>'
            f'<td>{row["基金代码"]}</td>'
            f'<td>{row["基金简称"]}</td>'
            f'<td>{row["偏离时间"]}</td>'
            f'<td>{spread_text}</td>'
            f'<td>{row.get("单位净值", "")}</td>'
            '</tr>'
        )
    note = f'<p class="hint">共触发 {total} 只，下表展示最近 {len(shown)} 只。</p>' if total > limit else ''
    return (
        '<table class="signal-table"><thead><tr>'
        '<th>方向</th><th>基金代码</th><th>基金简称</th><th>偏离时间</th>'
        '<th>偏离触发偏离值(%)</th><th>最新单位净值</th>'
        '</tr></thead><tbody>' + '\n'.join(rows) + '</tbody></table>' + note
    )


def export_html(selected, histories, all_period_data, triggered,
                longbond_data, longbond_stats_html, longbond_cards_html):
    fig = build_figure(selected, histories)
    chart_div = fig.to_html(
        full_html=False, include_plotlyjs='cdn', div_id='indexChart',
        config={'scrollZoom': True, 'displaylogo': False},
    )
    boxes = []
    for _, fund in selected.iterrows():
        code = fund['基金代码']
        if code not in histories:
            continue
        tip = (f'最新单位净值 {fund["单位净值"]:.4f}；'
               f'相对全部债券基金单位净值均值偏离 {fund["偏离率"]:+.2f}%；'
               f'偏离时间 {fund.get("偏离时间", "未计算")}；'
               f'偏离触发偏离值 {fund.get("偏离触发偏离值(%)", "")}%')
        boxes.append(
            f'<label class="fund-cb" style="color:{fund["color"]}" title="{tip}">'
            f'<input type="checkbox" data-code="{code}" checked '
            f'style="accent-color:{fund["color"]}"> {fund["基金简称"]}（{code}）</label>'
        )
    period_buttons = ''.join(
        f'<button class="pd-btn{" active" if key == PERIOD_SWITCH[0][0] else ""}" '
        f'data-p="{key}">{label}</button>' for key, label in PERIOD_SWITCH
    )
    html = (HTML_TEMPLATE
            .replace('__TITLE__', CHART_TITLE)
            .replace('__PANEL__', '\n  '.join(boxes))
            .replace('__PERIOD_BTNS__', period_buttons)
            .replace('__DATA_JSON__', json.dumps(all_period_data, ensure_ascii=False))
            .replace('__DEFAULT_PERIOD__', PERIOD_SWITCH[0][0])
            .replace('__CHART_DIV__', chart_div)
            .replace('__SIGNAL_TABLE__', build_signal_table(triggered))
            .replace('__LONGBOND_JSON__', json.dumps(longbond_data, ensure_ascii=False))
            .replace('__LONGBOND_STATS__', longbond_stats_html)
            .replace('__LONGBOND_CARDS__', longbond_cards_html))
    with open(OUTPUT_HTML, 'w', encoding='utf-8') as file:
        file.write(html)
    print(f'[完成] {OUTPUT_HTML}')
    print(f'[511130] 图表数据 {len(longbond_data["x"])} 个交易日；'
          f'事件 {len(longbond_data["events"])} 条')


def main():
    promote_fallback()   # 若上次因文件被占用写了回退文件，先合并回原CSV
    triggered, navs, industry_mean, _ = update_deviation_signal()
    selected, sample_count, peer_nav_mean = load_and_select()
    histories = {}
    for _, fund in selected.iterrows():
        code = fund['基金代码']
        nav_df = navs.get(code)
        if nav_df is None:
            print(f'[跳过] {code} {fund["基金简称"]}: 无在线净值数据')
            continue
        history = build_return_frame(nav_df, industry_mean)
        history = history[history['date'] >= SIGNAL_START_DATE]
        if history.empty:
            continue
        histories[code] = history
        print(f'{code} {fund["基金简称"]}: 净值偏离 {fund["偏离率"]:+.2f}%，'
              f'2025年以来基金收益 {history["fund_return"].iloc[-1]:.2f}%，'
              f'行业均值 {history["peer_return"].iloc[-1]:.2f}%')
    if not histories:
        raise RuntimeError('所有基金走势均获取失败')

    # 511130 拐点归因：拉取 30 年国债 ETF 行情与国债收益率
    print('[511130] 获取 30 年国债 ETF 行情与国债收益率...')
    longbond_etf = fetch_longbond_etf()
    longbond_yld = fetch_cn_yield()
    longbond_data = build_longbond_data(longbond_etf, longbond_yld)
    longbond_stats_html = build_longbond_stats(longbond_etf, longbond_yld)
    longbond_cards_html = build_longbond_cards_html(longbond_data['events'])
    print(f'[511130] 图表数据 {len(longbond_data["x"])} 个交易日；'
          f'事件 {len(longbond_data["events"])} 条')

    all_period_data = {
        key: build_period_data(selected, histories, key) for key, _ in PERIOD_SWITCH
    }
    export_html(selected, histories, all_period_data, triggered,
                longbond_data, longbond_stats_html, longbond_cards_html)


if __name__ == '__main__':
    main()
