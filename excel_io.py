# -*- coding: utf-8 -*-
"""Excel 输出统一助手。

解决两个问题：
1. 代码类列（000001、002910 等）必须按文本存储，避免 Excel 吃掉前导 0；
2. Excel 会给"数字以文本存储"的单元格加绿色小三角提示，本模块在 xlsx 内写入
   ignoredErrors 标记，打开时不再显示该提示。
"""
import os
import re
import zipfile

import pandas as pd
from openpyxl.utils import get_column_letter

# 需要按文本处理的代码类列名
CODE_COLS = ('代码', '基金代码', '股票代码', 'ETF代码', '板块代码', 'code')


def fix_code_series(series):
    """代码列统一成文本：去掉浮点尾巴，纯数字不足 6 位补 0（如 2910 -> 002910）。"""
    def fix(v):
        s = str(v).strip()
        if s.endswith('.0') and s[:-2].isdigit():
            s = s[:-2]
        if s.isdigit() and 0 < len(s) < 6:
            s = s.zfill(6)
        return s
    return series.map(fix)


def _insert_ignored_errors(xml, ranges):
    """写入忽略标记；先删除旧标记，避免重叠区间导致 Excel 不生效。"""
    if not ranges:
        return xml
    xml = re.sub(r'<ignoredErrors>.*?</ignoredErrors>', '', xml, flags=re.S)
    entries = ''.join(f'<ignoredError sqref="{r}" numberStoredAsText="1"/>' for r in ranges)
    block = '<ignoredErrors>' + entries + '</ignoredErrors>'
    # 依 OOXML 元素顺序，ignoredErrors 必须位于这些节点之前
    for tag in ('<drawing', '<legacyDrawing', '<tableParts', '<extLst'):
        pos = xml.find(tag)
        if pos != -1:
            return xml[:pos] + block + xml[pos:]
    return xml.replace('</worksheet>', block + '</worksheet>')


def coerce_numeric(df, text_cols):
    """非代码列尽量转为真正的数字：排序正确、负号保留、正号自动省略。"""
    for col in df.columns:
        if col in text_cols:
            continue
        s = df[col]
        if pd.api.types.is_numeric_dtype(s) or pd.api.types.is_datetime64_any_dtype(s):
            continue
        na = s.isna()
        txt = s.astype(str).str.strip()
        clean = txt.str.replace(',', '', regex=False)
        blank = na | clean.isin(['', 'nan', 'None', 'NaN', '<NA>', '—', '-', '--', '---', 'N/A'])
        if (~blank).sum() == 0:
            continue
        num = pd.to_numeric(clean.where(~blank), errors='coerce')
        if num[~blank].notna().mean() >= 0.99:
            df[col] = num
    return df


def _rewrite_sheets(path, sheet_ranges):
    """重写 xlsx，把 {sheet序号: [ranges]} 写入对应工作表。"""
    tmp = path + '.zip.tmp'
    with zipfile.ZipFile(path) as zin, zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            name = item.filename
            if name.startswith('xl/worksheets/sheet') and name.endswith('.xml'):
                num = name[len('xl/worksheets/sheet'):-len('.xml')]
                ranges = sheet_ranges.get(int(num)) if num.isdigit() else None
                if ranges:
                    data = _insert_ignored_errors(data.decode('utf-8'), ranges).encode('utf-8')
            zout.writestr(item, data)

    # 文件被 Excel 占用时重试几次，避免留下临时文件
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 5:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise PermissionError(f'{path} 正被占用（请先在 Excel 中关闭该文件）')
            import time
            time.sleep(1.5)


def suppress_text_number_warning(path):
    """对整个工作表区域写入忽略标记，彻底去掉"数字/日期以文本存储"的绿色小三角。"""
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True)
    sheet_ranges = {}
    for idx, ws in enumerate(wb.worksheets, start=1):
        max_row = ws.max_row or 1
        max_col = ws.max_column or 1
        sheet_ranges[idx] = [f'A1:{get_column_letter(max_col)}{max_row}']
    wb.close()

    _rewrite_sheets(path, sheet_ranges)


def coerce_percent(df, text_cols):
    """百分比列规范：'0.15%' 存为 0.0015 并套用百分比格式，保证显示与排序一致。"""
    pct_cols = []
    for col in df.columns:
        if col in text_cols:
            continue
        name_is_pct = str(col).strip() == '手续费'
        s = df[col]
        if pd.api.types.is_numeric_dtype(s):
            if name_is_pct:
                pct_cols.append(col)
            continue
        txt = s.astype(str).str.strip()
        na = s.isna()
        has_pct = txt.str.endswith('%') & ~na
        if has_pct.sum() > 0 and has_pct.sum() / (~na).sum() >= 0.9:
            num = pd.to_numeric(txt.str.rstrip('%').str.replace(',', '', regex=False),
                                errors='coerce') / 100
        elif name_is_pct:
            num = pd.to_numeric(txt.str.replace(',', '', regex=False), errors='coerce')
        else:
            continue
        if (~na).sum() and num[~na].notna().mean() >= 0.99:
            df[col] = num
            pct_cols.append(col)
    return pct_cols


def coerce_dates(df, text_cols):
    """把"2026/12/11"这类日期文本转为真正的日期，返回这些列名。"""
    date_cols = []
    for col in df.columns:
        if col in text_cols:
            continue
        s = df[col]
        if pd.api.types.is_datetime64_any_dtype(s) or pd.api.types.is_numeric_dtype(s):
            continue
        txt = s.astype(str).str.strip()
        txt = txt[~s.isna()]
        txt = txt[~txt.isin(['', 'nan', 'None', 'NaN', 'NaT', '<NA>'])]
        if len(txt) == 0:
            continue
        ok = txt.str.fullmatch(r'\d{4}[-/]\d{1,2}[-/]\d{1,2}([ T]\d{2}:\d{2}:\d{2})?')
        if ok.sum() == 0 or ok.mean() < 0.9:
            continue
        d = pd.to_datetime(txt.where(ok), errors='coerce', format='mixed')
        if d.notna().mean() >= 0.99:
            df[col] = pd.to_datetime(s, errors='coerce', format='mixed')
            date_cols.append(col)
    return date_cols


def save_excel(df, path, code_cols=CODE_COLS, suppress_warning=True):
    """写 xlsx 的统一规范：

    - 代码列：文本存储（保留 00/0 开头），整列文本格式；
    - 数值列：转为真正的数字（排序正确、负号保留、正号省略）；
    - 百分比列：存为小数并套用百分比格式（显示 0.15%，按期排序）；
    - 整表忽略"数字以文本存储"的绿色小三角提示。
    """
    df = df.copy()
    text_cols = [c for c in code_cols if c in df.columns]
    for col in text_cols:
        df[col] = fix_code_series(df[col])
    df = coerce_numeric(df, text_cols)
    pct_cols = coerce_percent(df, text_cols)
    date_cols = coerce_dates(df, text_cols)

    with pd.ExcelWriter(path, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name='列表')
        ws = writer.sheets['列表']
        for col in text_cols:
            idx = list(df.columns).index(col) + 1
            letter = get_column_letter(idx)
            for r in range(2, len(df) + 2):
                ws.cell(row=r, column=idx).number_format = '@'
            ws.column_dimensions[letter].width = 14
        for col in pct_cols:
            idx = list(df.columns).index(col) + 1
            for r in range(2, len(df) + 2):
                ws.cell(row=r, column=idx).number_format = '0.00%'
        for col in date_cols:
            idx = list(df.columns).index(col) + 1
            for r in range(2, len(df) + 2):
                ws.cell(row=r, column=idx).number_format = 'yyyy-mm-dd'
            ws.column_dimensions[get_column_letter(idx)].width = 12

    if suppress_warning and len(df):
        # 整表忽略“数字/日期以文本存储”提示，而不只是代码列
        ranges = [f'A1:{get_column_letter(max(len(df.columns), 1))}{len(df) + 1}']
        _rewrite_sheets(path, {1: ranges})
    return path
