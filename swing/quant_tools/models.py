"""预测模型工具：学习形式，输入输出严格按特征矩阵/序列批次约定。

  * 树模型/线性模型：``FeatureMatrix [N, F] -> PredictionOutput [N]``
  * 深度序列模型：``SequenceBatch [B, T, C] -> [B] / [B, H] / [B, C]``

模型只做预测，不直接下单；策略层再把预测分数转换为信号或权重。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from typing import Any, Callable, Mapping

import numpy as np

from .contracts import (
    FeatureMatrix,
    PredictionOutput,
    SequenceBatch,
    ToolSpec,
)


def default_threads() -> int:
    return max(1, min(6, (os.cpu_count() or 2) // 2))


class RidgeModelTool:
    """带截距的加权 Ridge 回归，公式与 ``research_v3.fit_ridge`` 一致。"""

    spec = ToolSpec(
        "model.ridge",
        "prediction_model",
        "learning",
        "feature_matrix",
        "prediction",
        "[N,D]",
        "[N]",
        version="1.0",
        description="加权 Ridge 回归，输入平面特征矩阵，输出每样本分数",
    )

    def __init__(self, *, alpha: float = 1.0):
        if alpha < 0:
            raise ValueError("alpha 必须非负")
        self.alpha = float(alpha)
        self.features: tuple[str, ...] | None = None
        self.coef: np.ndarray | None = None
        self.intercept = 0.0
        self.signature: str | None = None
        self.training: dict[str, Any] = {}
        self.task = "regression"

    @property
    def fitted(self) -> bool:
        return self.coef is not None and self.features is not None

    @classmethod
    def from_research(cls, model: Mapping[str, Any]) -> "RidgeModelTool":
        required = ("features", "coef", "intercept")
        if any(key not in model for key in required):
            raise ValueError("Ridge 模型缺少 features/coef/intercept")
        tool = cls(alpha=float(model.get("alpha", 1.0)))
        tool.features = tuple(str(item) for item in model["features"])
        tool.coef = np.asarray(model["coef"], dtype=np.float64)
        tool.intercept = float(model["intercept"])
        tool.signature = model.get("signature")
        tool.training = {
            "source": "research",
            "train_days": model.get("train_days"),
            "train_rows": model.get("train_rows"),
        }
        if len(tool.coef) != len(tool.features):
            raise ValueError("coef 与 features 长度不一致")
        return tool

    def fit(
        self,
        matrix: FeatureMatrix,
        *,
        sample_weight: np.ndarray | None = None,
    ) -> "RidgeModelTool":
        if not isinstance(matrix, FeatureMatrix):
            raise TypeError("Ridge 训练需要 FeatureMatrix")
        if matrix.target is None:
            raise ValueError("Ridge 训练需要 target")
        valid = matrix.valid_rows()
        if sample_weight is not None:
            weights = np.asarray(sample_weight, dtype=np.float64)
            if weights.shape != (matrix.sample_count,):
                raise ValueError("sample_weight 长度必须为 N")
            valid &= np.isfinite(weights) & (weights > 0)
        else:
            weights = (
                np.ones(matrix.sample_count, dtype=np.float64)
                if matrix.sample_weight is None
                else matrix.sample_weight
            )
        if not np.any(valid):
            raise ValueError("Ridge 没有可用训练样本")
        values = matrix.values[valid].astype(np.float64)
        target = matrix.target[valid].astype(np.float64)
        weight = weights[valid].astype(np.float64)
        weight = weight / weight.sum()
        design = np.column_stack((values, np.ones(len(values), dtype=np.float64)))
        gram = design.T @ (design * weight[:, None])
        rhs = design.T @ (target * weight)
        if self.alpha > 0:
            gram[np.arange(values.shape[1]), np.arange(values.shape[1])] += self.alpha
        try:
            solution = np.linalg.solve(gram, rhs)
        except np.linalg.LinAlgError:
            solution = np.linalg.lstsq(design * np.sqrt(weight)[:, None], target * np.sqrt(weight), rcond=None)[0]
        self.coef = solution[:-1].astype(np.float64)
        self.intercept = float(solution[-1])
        self.features = matrix.features
        payload = {
            "kind": "ridge",
            "features": list(self.features),
            "alpha": self.alpha,
            "coef": [float(value) for value in self.coef],
            "intercept": self.intercept,
        }
        self.signature = hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        predicted = values @ self.coef + self.intercept
        self.training = {
            "rows": int(len(target)),
            "alpha": self.alpha,
            "train_rmse": float(np.sqrt(np.average((target - predicted) ** 2, weights=weight))),
        }
        return self

    def predict(self, matrix: FeatureMatrix, *, task: str = "regression") -> PredictionOutput:
        if not self.fitted:
            raise ValueError("Ridge 模型尚未 fit")
        if not isinstance(matrix, FeatureMatrix):
            raise TypeError("Ridge 预测需要 FeatureMatrix")
        assert self.features is not None and self.coef is not None
        aligned = matrix.reorder_features(self.features)
        finite = np.isfinite(aligned.values)
        if aligned.mask is not None:
            finite &= aligned.mask
        valid = finite.all(axis=1)
        output = np.full(aligned.sample_count, np.nan, dtype=np.float64)
        if np.any(valid):
            output[valid] = aligned.values[valid] @ self.coef + self.intercept
        return PredictionOutput(
            values=output,
            task=task,
            axes=("sample",),
            labels={"sample": aligned.sample_ids} if aligned.sample_ids is not None else {},
            diagnostics={
                "model": "ridge",
                "alpha": self.alpha,
                "features": self.features,
                "signature": self.signature,
                "valid_samples": int(valid.sum()),
                "training": dict(self.training),
            },
        )

    run = predict


class XGBoostModelTool:
    """XGBoost 预测模型包装器；可训练新模型，也可适配现有研究模型。"""

    spec = ToolSpec(
        "model.xgboost",
        "prediction_model",
        "learning",
        "feature_matrix",
        "prediction",
        "[N,D]",
        "[N]",
        version="1.0",
        description="XGBoost 树模型，输入平面特征矩阵，输出每样本分数/概率",
    )

    def __init__(
        self,
        *,
        booster: Any | None = None,
        features: tuple[str, ...] | None = None,
        params: Mapping[str, Any] | None = None,
        task: str = "regression",
        signature: str | None = None,
        training: Mapping[str, Any] | None = None,
    ):
        self.booster = booster
        self.features = None if features is None else tuple(str(item) for item in features)
        self.params = dict(params or {})
        self.task = task
        self.signature = signature
        self.training = dict(training or {})

    @property
    def fitted(self) -> bool:
        return self.booster is not None and self.features is not None

    @classmethod
    def from_research(
        cls,
        model: Mapping[str, Any] | Any,
        *,
        features: tuple[str, ...] | None = None,
    ) -> "XGBoostModelTool":
        if isinstance(model, Mapping):
            booster = model.get("booster") or model.get("model")
            names = features or model.get("features")
            params = model.get("params") or {}
            signature = model.get("signature")
            task = (
                "classification"
                if params.get("objective") == "binary:logistic"
                else "regression"
            )
            training = {
                "source": "research",
                "train_days": model.get("train_days"),
                "train_rows": model.get("train_rows"),
            }
        else:
            booster = model
            names = features
            params = {}
            signature = None
            task = "regression"
            training = {"source": "research"}
        if booster is None:
            raise ValueError("XGBoost 模型缺少 booster")
        if not names:
            inferred = getattr(booster, "feature_names", None)
            names = tuple(inferred) if inferred else None
        if not names:
            raise ValueError("适配现有 XGBoost 模型必须提供 features 名称列表")
        return cls(
            booster=booster,
            features=tuple(str(item) for item in names),
            params=params,
            task=task,
            signature=signature,
            training=training,
        )

    @staticmethod
    def _xgboost() -> Any:
        try:
            import xgboost as xgb
        except ImportError as error:
            raise RuntimeError(
                "缺少可选依赖 xgboost，请先安装 requirements-optional.txt 中的依赖"
            ) from error
        return xgb

    def fit(
        self,
        matrix: FeatureMatrix,
        *,
        params: Mapping[str, Any] | None = None,
        rounds: int = 80,
        objective: str = "reg:squarederror",
    ) -> "XGBoostModelTool":
        if not isinstance(matrix, FeatureMatrix):
            raise TypeError("XGBoost 训练需要 FeatureMatrix")
        if matrix.target is None:
            raise ValueError("XGBoost 训练需要 target")
        valid = matrix.valid_rows()
        if not np.any(valid):
            raise ValueError("XGBoost 没有可用训练样本")
        xgb = self._xgboost()
        values = np.ascontiguousarray(matrix.values[valid], dtype=np.float32)
        target = matrix.target[valid].astype(np.float32)
        if objective == "binary:logistic":
            target = (target > 0).astype(np.float32)
            self.task = "classification"
        else:
            self.task = "regression"
        weight = (
            np.ones(len(target), dtype=np.float32)
            if matrix.sample_weight is None
            else matrix.sample_weight[valid].astype(np.float32)
        )
        configured = {
            "objective": objective,
            "eval_metric": "logloss" if objective == "binary:logistic" else "rmse",
            "tree_method": "hist",
            "max_bin": 128,
            "max_depth": 3,
            "eta": 0.05,
            "min_child_weight": 10.0,
            "subsample": 0.8,
            "colsample_bytree": 0.8,
            "reg_lambda": 10.0,
            "reg_alpha": 0.0,
            "seed": 20261216,
            "nthread": default_threads(),
            "verbosity": 0,
        }
        configured.update(dict(params or {}))
        configured["objective"] = objective
        configured.setdefault("nthread", default_threads())
        matrix_train = xgb.DMatrix(values, label=target, weight=weight, nthread=configured["nthread"])
        booster = xgb.train(configured, matrix_train, num_boost_round=int(rounds))
        self.booster = booster
        self.features = matrix.features
        self.params = configured
        self.signature = hashlib.sha256(booster.save_raw("json")).hexdigest()
        self.training = {
            "rows": int(len(target)),
            "rounds": int(rounds),
            "features": len(self.features),
        }
        return self

    def predict(self, matrix: FeatureMatrix) -> PredictionOutput:
        if not self.fitted:
            raise ValueError("XGBoost 模型尚未 fit")
        if not isinstance(matrix, FeatureMatrix):
            raise TypeError("XGBoost 预测需要 FeatureMatrix")
        assert self.features is not None
        aligned = matrix.reorder_features(self.features)
        finite = np.isfinite(aligned.values)
        if aligned.mask is not None:
            finite &= aligned.mask
        valid = finite.all(axis=1)
        output = np.full(aligned.sample_count, np.nan, dtype=np.float64)
        if np.any(valid):
            xgb = self._xgboost()
            values = np.ascontiguousarray(aligned.values[valid], dtype=np.float32)
            booster = self.booster
            if hasattr(booster, "inplace_predict"):
                try:
                    predicted = booster.inplace_predict(values)
                except (TypeError, ValueError, xgb.core.XGBoostError):
                    predicted = booster.predict(xgb.DMatrix(values))
            else:
                predicted = booster.predict(xgb.DMatrix(values))
            output[valid] = np.asarray(predicted, dtype=np.float64).reshape(-1)
        return PredictionOutput(
            values=output,
            task=self.task,
            axes=("sample",),
            labels={"sample": aligned.sample_ids} if aligned.sample_ids is not None else {},
            diagnostics={
                "model": "xgboost",
                "features": self.features,
                "signature": self.signature,
                "valid_samples": int(valid.sum()),
                "training": dict(self.training),
            },
        )

    run = predict


class SequenceModelTool:
    """深度序列模型适配器：``[B,T,C] -> [B] / [B,H] / [B,C]``。

    ``predictor`` 可以是任何接收 NumPy 数组并返回预测数组的函数，也可以是
    带 ``predict`` 方法的对象。需要 PyTorch/TensorFlow 的模型由调用方在
    ``predictor`` 中完成张量转换。
    """

    spec = ToolSpec(
        "model.sequence",
        "prediction_model",
        "learning",
        "sequence_batch",
        "prediction",
        "[B,T,C]",
        "[B] | [B,H] | [B,C]",
        version="1.0",
        description="LSTM/GRU/TCN/Transformer 等序列模型适配器",
    )

    def __init__(
        self,
        predictor: Callable[[np.ndarray], Any],
        *,
        task: str = "regression",
        output_mode: str = "scalar",
        signature: str | None = None,
    ):
        if not callable(predictor) and not hasattr(predictor, "predict"):
            raise TypeError("predictor 必须可调用或提供 predict 方法")
        if output_mode not in ("scalar", "sequence", "probabilities"):
            raise ValueError("output_mode 只能是 scalar/sequence/probabilities")
        if task not in ("regression", "ranking", "forecast", "classification"):
            raise ValueError("SequenceModelTool 不支持该 task")
        self.predictor = predictor
        self.task = task
        self.output_mode = output_mode
        self.signature = signature

    def predict(self, batch: SequenceBatch) -> PredictionOutput:
        if not isinstance(batch, SequenceBatch):
            raise TypeError("SequenceModelTool 需要 SequenceBatch")
        function = getattr(self.predictor, "predict", self.predictor)
        raw = function(batch.values)
        values = np.asarray(raw, dtype=np.float64)
        batch_size = batch.batch_size
        if self.output_mode == "scalar":
            if values.ndim == 2 and values.shape == (batch_size, 1):
                values = values[:, 0]
            if values.shape != (batch_size,):
                raise ValueError(f"scalar 模式输出应为 ({batch_size},)，当前 {values.shape}")
            axes = ("sample",)
            labels = {"sample": batch.sample_ids} if batch.sample_ids else {}
            task = self.task if self.task != "forecast" else "regression"
        elif self.output_mode == "sequence":
            if values.ndim != 2 or values.shape[0] != batch_size:
                raise ValueError(f"sequence 模式输出应为 ({batch_size},H)，当前 {values.shape}")
            axes = ("sample", "horizon")
            labels = {"sample": batch.sample_ids} if batch.sample_ids else {}
            labels["horizon"] = tuple(str(index) for index in range(values.shape[1]))
            task = self.task if self.task != "regression" else "forecast"
        else:
            if values.ndim != 2 or values.shape[0] != batch_size:
                raise ValueError(f"probabilities 模式输出应为 ({batch_size},C)，当前 {values.shape}")
            axes = ("sample", "class")
            labels = {"sample": batch.sample_ids} if batch.sample_ids else {}
            labels["class"] = tuple(str(index) for index in range(values.shape[1]))
            task = "classification"
        valid = batch.mask.any(axis=1) if batch.mask is not None else np.ones(batch_size, dtype=bool)
        if not np.all(valid):
            if values.ndim == 1:
                values = values.copy()
                values[~valid] = np.nan
            else:
                values = values.copy()
                values[~valid] = np.nan
        return PredictionOutput(
            values=values,
            task=task,
            axes=axes,
            labels=labels,
            diagnostics={
                "model": "sequence",
                "output_mode": self.output_mode,
                "signature": self.signature,
                "input_shape": list(batch.values.shape),
                "valid_samples": int(valid.sum()),
            },
        )

    run = predict


__all__ = [
    "RidgeModelTool",
    "SequenceModelTool",
    "XGBoostModelTool",
    "default_threads",
]
