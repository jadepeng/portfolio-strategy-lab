# A 股行业轮动候选策略（仅研究）

## 为什么不直接替换生产策略
现行 A 股五资产模型、盘中防线、真实账本及执行门控均按固定资产集合设计。
行业轮动先在现行 `strategy_core.api` 暴露独立研究接口，生产默认策略、
历史归档、订单生成、实盘资产表和美股账户均不改变。

## 策略假设
- 保留现行创业板、红利、国债、黄金、货币 ETF 的市场状态及跨市场风险预算。
- 白酒、医药等行业由调用者传入；不依据某一篇文章或 2026 年结果硬编码买入。
- 只从红利目标中高于 30% 保护线的部分划拨，行业合计不超过 20%，均为未经验证的默认候选参数。
  若现行红利目标低于保护线，不强制补足，也不增加科技仓位。
- 4/12 周行业相对红利动量均为正，绝对趋势位于上行 12 周均线上方，
  慢动量为正、快动量超过货币 ETF，才允许配置。
- 按快慢相对动量均值排名；新赢家须比仍合格的旧赢家高 2 个百分点才替换。
  旧赢家不合格、市场顶部警告、可用红利预算不足时撤销行业目标。
  红利自身弱势且没有可配置行业时，可将最多 20% 战术仓转货币 ETF。
- 信号按已完成周线生成；下一周开盘执行前一周信号。
  同口径基线和候选均初始持有货币、包含双边费用、15% 双边换手死区；
  权益风险减仓优先（超过 4 个百分点或退出资产），不受死区阻断。
  两条曲线不是历史冻结净值的精确复刻，执行模型有意统一为次周开盘。

## 数据与运行
提供完整且同一复权口径的周开盘/收盘 CSV，列名：
`week_start,tech,red,bond_511260_adj,gold_518880_adj,cash_511880_adj,liquor,healthcare`。
每行对应一个已完成交易周，日期标签必须与现行周频模型一致。
行业列使用实际可交易 ETF 的历史数据，开盘价为该周首个交易日的复权开盘价。
不得用最新成分股回填历史、不得使用收盘价替代开盘价、不得前填缺失行情。
仓库原始五资产周数据不包含所需白酒/医药行情与完整周开盘，因此不能凭空给出收益。
若需要超出仓库快照的日期，请同时提供相同覆盖期的市场成交数据和美股周线，
其时点应遵守现有跨市场数据对齐契约；本研究入口不是交易日历或行情鲜度门控。

```bash
python -m scripts.research_sector_rotation --closes closes.csv --opens opens.csv \
  --sectors liquor healthcare --holdout-start 2025-01-01 --out research_outputs/sector_rotation
python -m pytest tests/test_sector_rotation.py -q
```

输出两套逐周目标、选择原因、相对动量、持仓、净值、费用、信号来源周，
以及总收益、年化收益、最大回撤、波动和换手对比。
应在共同可交易时间区间完成滚动样本外验证（包括弱市、成长牛市和震荡阶段），
报告不同参数、交易成本敏感性及年度分段收益；不能针对 2026 年单期收益挑参数。
研究回放尚未纳入日内止损、T+1、涨跌停、停牌、流动性与整手约束，
不能直接作为实盘交易票据来源。生产启用必须另行扩展资产注册、
数据门控、盘中风控、决策票据、持仓账本和 Web 展示，并做全量回归。

## 公开行情与固定留出验证

```bash
python -m pip install -r requirements-open-source.txt
python -m scripts.fetch_sector_research_data --start 2020-01-06 --out market_data/sector_research
python -m scripts.research_sector_rotation --closes market_data/sector_research/closes.csv --opens market_data/sector_research/opens.csv --market market_data/sector_research/market.csv --us market_data/sector_research/us.csv --manifest market_data/sector_research/manifest.json --sectors liquor healthcare bank --holdout-start 2025-01-01 --sensitivity --out research_outputs/sector_rotation
```

默认候选 ETF 为白酒 512690.SH、医疗 512170.SH、银行 512800.SH，可重复传入
`--sector key=code` 覆盖，须自行核对标的与费用。下载器独立于生产资产注册表，
复用 efinance / Eastmoney 与 Yahoo Finance，按已验证交易日历严格校验日线，
取完整周首日开盘和末日收盘；缺任意预期交易日即拒绝输出，不填充、不跳过停牌。
按最晚资产历史起点截取共同可交易完整周（因此不保证从指定日期开始）。
行情文件记录来源、共同区间、复权方式和 SHA-256 校验和；前复权历史并非点时归档。

留出日期须事先确定，至少 52 周前置历史与 13 周留出期。默认参数固定，
不使用留出数据挑选参数；留出区间沿用历史持仓和信号，计入第一周收益，
年度收益采用上一年末净值为基准。报告 Calmar、零无风险利率 Sharpe、费用、
换手和年度收益。敏感性情景包含短/长窗口、较低上限、双倍费用，
每一情景与同费用基线对照。留出结果属于回顾性伪样本外检验，
并非真正前瞻验证，也未实现滚动训练选参。若源数据不可用则不会生成新回测。

## 风险门控分层与自动研究任务

默认保守候选继续在顶部警告时退出行业仓，且任何已识别的全市场恐慌放量下跌
均阻断行业轮动。敏感性报告新增 `broad_panic_only`：只在全市场恐慌时阻断行业，
允许科技拥挤预警期间相对/绝对趋势合格的消费或防御板块参与。
此模式用于检验「科技退潮不等于所有行业退潮」这一假设，默认不启用，
也不能凭留出收益挑选模式。

独立 GitHub Actions 工作流 `Sector rotation public-data research` 尝试从公开行情
生成真实数据回测；失败会明确显示，不影响常规回归测试。仅上传指标与数据来源清单，
不提交供应商原始行情、不修改主分支或生成实盘订单。
