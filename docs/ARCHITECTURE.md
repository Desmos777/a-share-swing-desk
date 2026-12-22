# 架构与数据流

## 总览

```mermaid
flowchart LR
    B["本机浏览器<br/>127.0.0.1:18731"] -->|"本地 HTTP + 会话令牌"| D["desktop.py<br/>本机服务"]
    D --> S["strategy_desk.py<br/>决策与组合服务"]
    D --> T["quant_tools<br/>工具组合"]
    S --> E["strategy_engine / strategy_plugins<br/>规则与风控"]
    S --> R["strategy_study / strategy_portfolio<br/>模拟撮合与分账"]
    S --> V["strategy_data / decision_market<br/>时点截面与市场宽度"]
    D --> F["feed / market_sources"]
    F -->|"HTTPS 公开行情与公告"| P["腾讯 / 新浪 / 东方财富 / 深交所"]
    F --> M["market.sqlite3<br/>公开行情、快照与校验记录"]
    V --> M
    R --> M
    S --> DB["strategy_desk.sqlite3<br/>设置与不可变结果快照"]
    D --> REP["strategy_report<br/>Excel / JSON 导出"]
    D --> A["rdagent/replay.py<br/>仅行情的收盘封存"]
    A --> Q["rdagent/replays/close-日期/<br/>离线回放输入"]
```

数据、设置和导出都留在本机。`desktop.py` 只绑定回环地址并由浏览器访问；不会主动监听公网接口。

## 核心模块

| 文件 | 职责 |
| --- | --- |
| `swing.py` | 统一入口：桌面、自检、同步、回测等子命令 |
| `swing/desktop.py` | 本机 HTTP 服务、静态前端、API 白名单、请求大小与来源校验、后台任务 |
| `swing/strategy_desk.py` | 决策总览、自选组合、回放、回测、快照存档与同步编排 |
| `swing/strategy_plugins/trend_ladder.py` | 现行主策略「趋势加仓波段」v3.0 的规则与风控插件 |
| `swing/strategy_plugins/selected_wave.py` | 指定代码与自选组合使用的「自选波段」v1.1 |
| `swing/strategy_engine.py` | 仓位、止损、止盈、加仓、优先级与开盘成交约束 |
| `swing/strategy_study.py` | 单票/多票模拟账本、费用、净值、滚动检验与稳定性分析 |
| `swing/strategy_portfolio.py` | 多个独立仓位共享现金、行业额度和回撤的组合账本 |
| `swing/strategy_store.py` | 偏好、设置、锁定与不可变历史快照，摘要校验 |
| `swing/strategy_api.py` | 规则插件契约、证券/信号/票据/风险的数据结构与摘要 |
| `swing/strategy_data.py` | 只基于信号时点可得数据的滚动窗口、技术特征和会话数据 |
| `swing/decision_market.py` | 沪深 300 基准、市场宽度、行业强度与按日截面 |
| `swing/market.py` | 行情库结构、单位、校验条件、首次公开历史引导与本地写入锁 |
| `swing/market_sources.py` | 腾讯、新浪、东方财富、Tushare 的适配、限流和交叉核验 |
| `swing/feed.py` | 交易时段判定、定时/手动同步、盘中快照与状态 |
| `swing/strategy_calendar.py` | 深交所交易日历的保存、校验与下一交易日判断 |
| `swing/strategy_indices.py`、`style_data.py`、`swing/strategy_topics.py` | 辅助指数/公开风格快照与概念数据的可选核验 |
| `swing/strategy_report.py`、`strategy_review.py`、`strategy_resilience.py`、`strategy_audit.py` | 报告生成、同条件复核、稳健性复核和事后行情抽查 |
| `swing/strategy_health.py` | 只读自检、检查点和备份核验 |
| `swing/data_layer.py`、`swing/quant_tools/` | 惰性只读数据层、指标/因子/策略/模型工具与工具组合记录 |
| `swing/web/` | 无外部 CDN 的本地单页界面 |
| `quant_data/sources.py` | 公开 HTTP 数据源适配器与本地限流冷却 |
| `rdagent/replay.py` | 保存当日首份只含行情的收盘快照，供离线回放 |
| `native/` | 可选的原生加速源码与构建脚本；主流程不要求预编译 DLL |

## 本地数据

| 路径 | 内容 | 是否进入 Git |
| --- | --- | --- |
| `data/market.sqlite3` | 公开日线、行情快照、财务公告摘要、交易日历、来源核验记录 | 否 |
| `data/strategy_desk.sqlite3` | 模拟设置、候选计划、回测和组合快照 | 否 |
| `data/tool_lab.sqlite3` | 工具组合运行历史 | 否 |
| `data/backups/desk-*` | 自检创建的本地检查点 | 否 |
| `output/` | 生成的 Excel/JSON、自检结果、错误分类日志 | 否 |
| `quant_data/index_kline.csv` | 首次引导下载的公开参考指数缓存 | 否 |
| `quant_data/indices/`、`styles/`、`sessions/` | 按日校验的辅助快照、风格/概念快照、交易所日历 | 否 |
| `rdagent/replays/close-YYYY-MM-DD/` | 当日首份行情的只读封存及清单 | 否 |

`.gitignore` 对上述动态目录做了明确排除。测试只使用临时数据库与合成数据。

## 策略与模拟的关键性质

1. **时点优先。** 技术特征只用截至信号日的信息；财务公告按公告日之后的可用日进入数据层；同步时间和来源证据是决策前置条件之一。
2. **规则可追踪。** 每个计划、交易约束、风控决定和参数版本都进入带摘要的结果快照。历史快照默认按原参数回看，不因后来改设置而重写。
3. **成交不等于信号。** 收盘后生成计划，下一交易日开盘检查价格区间、涨跌停、停牌、除权、交易板最低股数、费用、现金和风险限制后，才在模拟账本里入账。
4. **分账。** 多票组合共享本金、行业额度与回撤约束，但每个波段独立结算费用和损益。未平仓与已平仓分别呈现，未平仓不计入已完成波段的胜率。
5. **单位统一。** 边界上股票价格用整数分，数量用股，成交量用整数手，成交额用元，收益率用小数；报告展示层再换算成元或百分比。
6. **失败即停用。** 行情、公告、同步回执或快照校验不通过时，相关数据隔离或流程停止，不回填成假数据，也不沿用过期信号。

## 本地服务安全边界

- 服务仅绑定 `127.0.0.1:18731`，校验 `Host`、`Origin` 与自定义 `X-Swing-Session` 请求头；会话令牌在进程启动时随机生成并插入首屏页面。
- 响应带 CSP、`nosniff`、referrer policy 和 `no-store` 缓存头；不加载远程脚本、字体或分析像素。
- 前端只调用显式白名单里的动作；历史报告/手册定位限制在项目允许路径内，拒绝路径穿越和符号链接。
- 不含注册、登录云服务、上传或遥测接口。把端口暴露到公网并不受支持。
- 可选 Tushare Token 不在项目树中保存，而是用当前 Windows 用户的 DPAPI 加密到 `%LOCALAPPDATA%\SwingDesk\tushare.dpapi`。

更详细的隐私边界见 [PRIVACY.md](PRIVACY.md)，安全报告方式见 [SECURITY.md](../SECURITY.md)。
