"""A 股量化工具层：指标、因子、策略与预测模型。

工具层的边界：

  * 数据来源只通过 ``data_layer.MarketData / DataBlock`` 进入；
  * 函数型工具（指标、因子）返回数值/序列/截面；
  * 算法型工具（策略）返回信号序列和交易意图，不自动下单；
  * 学习型工具（模型）返回预测分数、概率或预测序列；
  * 所有工具通过 ``ToolSpec`` 声明输入输出形状，并可注册到 ``ToolRegistry``。
"""

from .adapters import feature_matrix, panel_input, sequence_batch, series_input
from .contracts import (
    FactorOutput,
    FeatureMatrix,
    OrderIntent,
    PanelInput,
    PortfolioOutput,
    PredictionOutput,
    SequenceBatch,
    SeriesInput,
    SeriesOutput,
    StrategyOutput,
    ToolSpec,
)
from .factors import (
    FactorInfo,
    FactorTool,
    builtin_factor_tools,
    combine_factors,
    factor_catalog,
    factor_index,
)
from .indicators import IndicatorTool, builtin_indicator_tools
from .models import RidgeModelTool, SequenceModelTool, XGBoostModelTool
from .registry import ToolRegistry, default_registry, validate_io
from .compositions import (
    ComboSpec,
    FactorComponent,
    builtin_combinations,
    causal_percentile,
    combo_index,
    evaluate_combo,
    parse_combo,
)
from .history import RunHistory
from .strategies import (
    CompositeWaveConfig,
    CompositeWaveStrategy,
    SwingConfig,
    SwingWaveStrategy,
    TopKEqualWeightStrategy,
    builtin_strategy_tools,
)

__all__ = [
    "FactorOutput",
    "FactorInfo",
    "FactorTool",
    "ComboSpec",
    "FactorComponent",
    "FeatureMatrix",
    "IndicatorTool",
    "OrderIntent",
    "PanelInput",
    "PortfolioOutput",
    "PredictionOutput",
    "RidgeModelTool",
    "RunHistory",
    "SequenceBatch",
    "SequenceModelTool",
    "SeriesInput",
    "SeriesOutput",
    "CompositeWaveConfig",
    "CompositeWaveStrategy",
    "StrategyOutput",
    "SwingConfig",
    "SwingWaveStrategy",
    "ToolRegistry",
    "ToolSpec",
    "TopKEqualWeightStrategy",
    "XGBoostModelTool",
    "builtin_factor_tools",
    "builtin_combinations",
    "builtin_indicator_tools",
    "builtin_strategy_tools",
    "combine_factors",
    "causal_percentile",
    "combo_index",
    "default_registry",
    "factor_catalog",
    "factor_index",
    "evaluate_combo",
    "feature_matrix",
    "panel_input",
    "parse_combo",
    "sequence_batch",
    "series_input",
    "validate_io",
]
