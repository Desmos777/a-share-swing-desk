# 量化工具层（`quant_tools`）

`quant_tools` 是策略台「工具组合」页面使用的本地研究工具包。它只做数值计算和历史记录，不连接券商，也不会产生真实委托。

## 模块

| 模块 | 职责 |
| --- | --- |
| `data_layer.py` | 只读 SQLite 快照、惰性 `DataBlock`、时点股票池、因果复权 |
| `quant_tools/contracts.py` | 指标、因子、策略和模型的输入/输出契约 |
| `quant_tools/indicators.py` | EMA、MACD、RSI、KDJ、ATR 等技术指标 |
| `quant_tools/factors.py` | 内置因子目录、因子计算、合成与因果分位 |
| `quant_tools/strategies.py` | 单票波段、组合加权和时间切分示例策略 |
| `quant_tools/compositions.py` | 组合定义、解析、评估和展示 |
| `quant_tools/models.py` | Ridge、可选 XGBoost 与序列模型的工具封装 |
| `quant_tools/workbench.py` | 工具目录、组合运行和历史查询服务 |
| `quant_tools/history.py` | 工具研究记录，保存在 `data/tool_lab.sqlite3` |

## 时间与单位约定

- 日线表 `bars` 的 `op/hi/lo/cl` 是整数分，`vol` 是手；`amount` 是元。界面和导出的金额列是元，内部记账和快照求常见于 `strategy_api.py` 的分单位。
- 股票代码始终按六位字符串处理，例如 `000001`。
- 复权默认使用仅依赖当前及历史权益事件的因果复权，价格原始值可用 `adjust="none"`。
- 缺失、停牌和被隔离的行情不会被填成前值；指标与因子只使用信号时点及之前可用的数据。
- 回测成交基于信号日收盘后的计划与下一交易日开盘的约束检查，不保证真实成交。

## 用法示例

先安装依赖，然后在项目根目录运行：

```python
import sys
sys.path.insert(0, "swing")
import data_layer as dl
import quant_tools as qt

with dl.MarketData() as data:
    series = qt.series_input(data, "000001", seq_len=120)
    registry = qt.default_registry()
    wave = registry.run("strategy.swing_wave", series)
    print(wave.signals.shape, [order.to_dict() for order in wave.orders])
```

示例需要本机已有通过核验的行情数据。没有数据时先按根目录 [README](../../README.md) 的步骤完成首次同步。

## 边界

- 这里提供的是研究工具，不构成投资建议，也不承诺任何收益。
- 新增指标、因子、策略或模型时，请实现 `ToolSpec` 声明的输入输出，并在测试中覆盖缺失数据、长度不足和时点安全。
- XGBoost 是可选依赖，见 `requirements-optional.txt`。没有安装时，其他工具仍可使用。
