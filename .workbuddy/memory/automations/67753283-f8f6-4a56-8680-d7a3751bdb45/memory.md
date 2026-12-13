# 自动化执行记录：核心ETF实时涨跌幅监控（同花顺）

## 任务概述
读取 etf_core_list.xlsx（124只ETF），交易时段用同花顺 iFinD 取实时涨跌幅，每10分钟一个时间点累积到同一 HTML 折线图（悬停显示数据）+ 右侧涨幅/跌幅 TOP5 表格。

## 关键架构（已落地）
- 脚本：`etf_realtime_monitor.py`
  - `prepare`：输出同花顺代码分批清单（sh561990→561990.SH，每批10个，共13批）
  - `ingest <quotes.json>`：接收 {ifind代码:涨跌幅} → 追加快照到 `etf_realtime_data/YYYY-MM-DD.json`（按时间排序去重）→ 渲染 `etf_core_realtime.html`
- 数据源：同花顺 MCP `security_highfreq_quotes`，参数 market=基金 / data_mode=real_time / indicators=最新价,涨跌幅
  - **必须串行逐批调用**，并行会触发 429 限流（个人轻量用户）
  - 注意：highfreq 模式返回的是每根bar自身涨跌幅，不是相对昨收的累计涨跌幅，故实时快照用 real_time 模式
- 图表：ECharts 本地内嵌 echarts.min.js；trigger=item、showSymbol=false、悬停高亮该条线；124条线不同色

## 自动化配置
- id: 67753283-f8f6-4a56-8680-d7a3751bdb45
- rrule: `FREQ=HOURLY;INTERVAL=1;BYDAY=MO,TU,WE,TH,FR;BYMINUTE=5,15,25,35,45,55`（每小时 :05/:15/... 即每10分钟）
  - 调度系统限制：BYHOUR/BYMINUTE 只接受单值或 HOURLY 下的分钟列表，无法用 DAILY 表达多时间点
  - 任务内第0步判断交易时段（9:25-11:30、13:00-15:00），非交易时段冗余触发直接跳过
- prompt：交易时段判断 → prepare → 逐批串行调同花顺 → 写 _quotes_auto.json → ingest → present_files

## 执行历史
- 2026-11-30 22:xx（首次运行，收盘后）：串行取全124只ETF当日收盘涨跌幅，注入并渲染成功。
  - 涨幅TOP3：科创半导体设备ETF华泰柏瑞 +11.26%、专精特新ETF富国 +10.04%、芯片ETF国泰 +10.02%
  - 跌幅TOP3：银行ETF富国 -1.40%、煤炭ETF国泰 -0.78%、红利ETF华泰柏瑞 -0.65%
  - 收盘后重复取数快照相同，已清理仅保留1条基线快照，待交易时段逐点累积
  - 浏览器截图验证因沙箱环境无法启动，改用程序校验 HTML 数据一致性（通过）
