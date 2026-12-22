# A 股波段策略台 · A-Share Swing Desk

仓库主页：<https://github.com/Desmos777/a-share-swing-desk>

一个面向 **A 股波段规则研究与模拟回测** 的本地优先工具：Windows 本机 Web 界面、可复现的时点数据、多源收盘核验、带费用与风控的模拟账本，以及可追溯的 Excel/JSON 导出。

> **仅用于学习、研究与模拟，不构成投资建议。** 程序不连接券商、不读取真实持仓、不自动下单；页面中的「成交」「现金」「持仓」均为规则产生的模拟结果。历史表现不代表未来收益。真实交易前请以券商和交易所信息为准，并自行承担风险。

## 它解决什么问题

散落的 K 线脚本通常会把「收盘信号、次日能否成交、仓位约束和费用」混在一起，也不容易回答某个结果究竟用了哪一版规则。这个项目把这些步骤分开：

- **先验数据，再谈信号。** 在交易日收盘后从多个公开来源核对交易日、代码、价量、指数与公告；缺证据的记录不会伪装成有效成交。
- **规则、风控、账本分离。** 策略插件只给出意图和条件，公共引擎负责整手、T+1、涨跌停、停牌、现金、行业额度、回撤和费用，模拟账本逐票分账。
- **历史结果不可悄悄重写。** 设置、计划、回测和组合变更保存为带 SHA-256 摘要的不可变快照；回看旧记录不会自动套用新设置。
- **本地优先。** 数据、凭据和导出都留在本机；界面只监听回环地址，没有遥测或远程账户。

## 当前能力

| 模块 | 能力 |
| --- | --- |
| 决策总览 | 沪深 300 趋势、市场宽度、行业方向、候选及逐项入场依据 |
| 自选组合 | 1–10 只股票共用模拟本金，逐票独立分仓，支持留存计划和次日开盘模拟复核 |
| 策略回测 | 指定代码、起止日期和本金；逐笔模拟成交、费用、已平/未平波段、回撤与滚动窗口 |
| 策略插件 | 默认「趋势加仓波段」v3.0；指定代码/自选组合使用「自选波段」v1.1 |
| 行情与数据 | 腾讯/新浪价量、东方财富成分与公告、深交所日历；可选 Tushare 复核；来源状态与隔离记录 |
| 历史复盘 | 保存并回看收盘决策、回测、设置和组合变更；原始快照同步导出为 Excel/JSON |
| 工具组合 | 本地只读数据层、指标/因子/规则工具及研究运行历史（`swing/quant_tools`） |
| 维护 | 只读自检、本地检查点、备份核验、行情快照封存和事后抽查命令 |

本仓库由原项目当前的策略台核心整理而来，**不包含**旧版券商对账/实盘账本、账户与持仓记录、历史研究实验、大模型训练文件、第三方参考资料、运行环境和任何用户数据。

## 快速开始

### 环境要求

- Windows 10/11，64 位 Python 3.11 或更高版本
- 首次运行及同步需要访问公开行情/公告接口的互联网连接
- 足够存放全 A 日线、SQLite 缓存和导出文件的本地磁盘空间（建议预留数 GB）

> 新克隆的仓库**没有预置行情库、账户库或回测报告**。首次启动会自动引导公开参考指数与历史公告摘要；正式信号需要在一个交易日 **15:30（北京时间）后** 完成至少一次多源收盘同步。首次同步下载的数据较多。

### 安装并启动

在 PowerShell 中进入仓库目录：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

然后双击 `启动波段助手.cmd`，或运行：

```powershell
.\.venv\Scripts\python.exe -X utf8 swing.py --desktop
```

界面地址为 `http://127.0.0.1:18731`。只想启动服务而不自动开浏览器，可加 `--no-open`。

### 首次核验与体验

1. 首次启动会在本机生成 `data/market.sqlite3`、参考指数缓存，并补全历史公告索引。等待界面就绪。
2. 在一个 A 股交易日 15:30 后点击「多源更新」，或在终端运行：

   ```powershell
   .\.venv\Scripts\python.exe -X utf8 swing.py sync-all
   .\.venv\Scripts\python.exe -X utf8 swing.py doctor
   ```

3. 打开界面，在「资金与规则」确认模拟本金和交易板；在「策略回测」填入 1–10 只六位代码、日期区间和本金即可离线回放已有行情。
4. 详细操作见 [使用说明](docs/USAGE.md)。

可选依赖：XGBoost 模型仅在工具组合中按需使用，安装 `requirements-optional.txt` 即可；核心策略和回测不依赖它。

## 常用命令

Windows 下将 `python` 替换为 `.\.venv\Scripts\python.exe`。

| 命令 | 说明 |
| --- | --- |
| `python swing.py doctor` | 只读自检，写入 `output/策略台自检.txt` |
| `python swing.py sync-all` | 多源同步；交易日 15:30 后正式核验收盘 |
| `python swing.py coverage` | 查看数据覆盖、来源状态和同步任务 |
| `python swing.py backtest --code 600000 --start 2025-11-01 --end 2026-12-22 --cash 100000` | 回测指定股票（示例参数，不构成选股建议） |
| `python swing.py replay YYYY-MM-DD` | 按当前规则重算指定历史日，只用于回看 |
| `python swing.py daily --json` | 查看/导出最近核验日决策 |
| `python swing.py export <编号>` | 将已有快照导出为 Excel |
| `python swing.py checkpoint` / `verify-backup` | 创建 / 核验本地检查点 |
| `python swing.py tushare-config` | 通过隐藏输入配置可选 Tushare Token（DPAPI 加密） |

每项命令的 `--help` 提供完整参数。`swing.py --help` 可查看命令列表。

## 项目结构

```text
.
├─ swing.py                    # 统一入口
├─ 启动波段助手.cmd / 一键自检.cmd
├─ swing/
│  ├─ desktop.py               # 回环地址本地服务与安全校验
│  ├─ strategy_desk.py         # 策略台服务：总览、组合、回测、快照
│  ├─ strategy_engine.py       # 仓位/风控/交易约束
│  ├─ strategy_plugins/        # 趋势加仓波段、自选波段
│  ├─ market.py / market_sources.py / feed.py
│  ├─ strategy_study.py / strategy_portfolio.py
│  ├─ strategy_store.py / strategy_api.py
│  ├─ strategy_report.py       # Excel/JSON 报告
│  ├─ quant_tools/             # 指标、因子、工具组合
│  └─ web/                     # 无外部 CDN 的本机界面
├─ quant_data/sources.py       # 公开数据源适配
├─ rdagent/replay.py           # 仅行情的收盘快照封存
├─ native/                     # 可选原生加速源码与构建脚本
├─ docs/                       # 使用说明、架构、隐私
├─ tests/                      # 离线合成数据测试
├─ requirements.txt
└─ .gitignore                  # 排除本地数据库、报告、凭据与运行环境
```

更细的数据流和模块职责见 [架构与数据流](docs/ARCHITECTURE.md)。

## 数据、隐私与安全

- 发布物**不包含**任何真实账户、委托、成交、持仓、截图、回测报告、数据库、Token 或本机绝对路径。
- 运行后生成的 `data/`、`output/`、`quant_data/` 动态文件、`rdagent/replays/` 和 `.venv/` 均已加入 `.gitignore`。它们可能包含你的模拟股票选择和金额，分享前请脱敏。
- 没有遥测，也没有云端账户。可选 Tushare Token 由 Windows 当前用户 DPAPI 保护，保存在项目外。
- 程序自动从公开接口取数并保留核验证据，但**不保证**来源数据完整、无延迟或永久可用；数据不足时会停止对应决策，而不是补造。
- 新安装的本地库只包含首次引导的近似历史索引，不附带完整历史成分/停复牌库。可回测的日期范围取决于已同步的数据和 60 个交易日预热窗口；依赖历史逐日成分的全市场回放需要自行导入有来源的时点数据。

请阅读 [隐私与数据处理说明](docs/PRIVACY.md) 和 [安全策略](SECURITY.md)。发现漏洞请通过 GitHub 私密报告提交，不要公开粘贴真实数据或凭据。

## 测试与贡献

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

测试只使用内存或临时目录中的合成数据，不访问真实账户或行情。欢迎提交缺陷修复、文档、测试与新的工具组合；参与前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 许可证

本项目以 [MIT License](LICENSE) 发布。第三方公开数据源、商标和可能另行构建的原生依赖不受该许可证重新授权；使用和再分发数据时请遵守各来源的条款。
