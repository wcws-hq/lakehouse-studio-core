# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Train a small scikit-learn model on a warehouse table export and log it to MLflow.

Run as `python -m app.ml.train_job <spec.json>` (a subprocess keeps mlflow's global state out of the API process).
The last line printed is a JSON object with the run id.
"""
import json
import sys
import warnings

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import mlflow  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from mlflow.data.dataset_source import DatasetSource  # noqa: E402
from mlflow.models import infer_signature  # noqa: E402
from sklearn.base import clone  # noqa: E402
from sklearn.compose import ColumnTransformer  # noqa: E402
from sklearn.ensemble import (GradientBoostingClassifier, GradientBoostingRegressor,  # noqa: E402
                              RandomForestClassifier, RandomForestRegressor)
from sklearn.impute import SimpleImputer  # noqa: E402
from sklearn.linear_model import LogisticRegression, Ridge  # noqa: E402
from sklearn.metrics import (accuracy_score, f1_score, log_loss, mean_absolute_error, mean_squared_error,  # noqa: E402
                             precision_score, r2_score, recall_score, roc_auc_score)
from sklearn.model_selection import train_test_split  # noqa: E402
from sklearn.pipeline import Pipeline  # noqa: E402
from sklearn.preprocessing import OneHotEncoder, StandardScaler  # noqa: E402

warnings.filterwarnings("ignore")


def build_estimator(algorithm: str, task: str, hp: dict, seed: int):
    if algorithm == "linear":
        return Ridge(alpha=float(hp.get("alpha", 1.0))) if task == "regression" else LogisticRegression(C=float(hp.get("C", 1.0)), max_iter=1000)
    n = int(hp.get("n_estimators", 100))
    depth = int(hp["max_depth"]) if hp.get("max_depth") else None
    if algorithm == "random_forest":
        cls = RandomForestRegressor if task == "regression" else RandomForestClassifier
        return cls(n_estimators=n, max_depth=depth, random_state=seed)
    cls = GradientBoostingRegressor if task == "regression" else GradientBoostingClassifier
    return cls(n_estimators=n, max_depth=depth or 3, learning_rate=float(hp.get("learning_rate", 0.1)), random_state=seed)


class WarehouseTableSource(DatasetSource):
    """Where a training frame came from: a table of one of the workspace engines."""

    def __init__(self, engine: str, table: str):
        self.engine, self.table = engine, table

    @staticmethod
    def _get_source_type() -> str:
        return "warehouse_table"

    def load(self, **kwargs):
        raise NotImplementedError("Read the table through its engine")

    @staticmethod
    def _can_resolve(raw_source) -> bool:
        return False

    @classmethod
    def _resolve(cls, raw_source):
        raise NotImplementedError

    def to_dict(self) -> dict:
        return {"engine": self.engine, "table": self.table}

    @classmethod
    def from_dict(cls, source_dict: dict):
        return cls(source_dict["engine"], source_dict["table"])


def main(spec: dict) -> dict:
    df = pd.read_parquet(spec["data_path"])
    target, features = spec["target"], spec["features"]
    df = df.dropna(subset=[target]).reset_index(drop=True)
    if len(df) < 8:
        raise SystemExit(f"Need at least 8 rows with a non-null target, found {len(df)}")
    X = df[features].copy()
    y = df[target]
    for c in features:
        if pd.api.types.is_datetime64_any_dtype(X[c]):
            X[c] = (X[c] - pd.Timestamp(0, tz=X[c].dt.tz)).dt.total_seconds()  # epoch seconds, NaN for NaT
    numeric = [c for c in features if pd.api.types.is_numeric_dtype(X[c]) and not pd.api.types.is_bool_dtype(X[c])]
    categorical = [c for c in features if c not in numeric]
    for c in numeric:
        X[c] = X[c].astype("float64")
    for c in categorical:
        X[c] = X[c].astype("object").where(X[c].notna(), None).map(lambda v: None if v is None else str(v))

    task = spec["task"]
    if task == "auto":
        task = "regression" if pd.api.types.is_numeric_dtype(y) and y.nunique() > 10 else "classification"
    if task == "regression":
        y = y.astype("float64")
    else:
        y = y.astype(str)
    stratify = y if task == "classification" and y.value_counts().min() >= 2 and len(df) * spec["test_size"] >= y.nunique() else None
    X_tr, X_te, y_tr, y_te = train_test_split(X, y, test_size=spec["test_size"], random_state=spec["seed"], stratify=stratify)

    pre = ColumnTransformer([
        ("num", Pipeline([("impute", SimpleImputer(strategy="median")), ("scale", StandardScaler())]), numeric),
        ("cat", Pipeline([("impute", SimpleImputer(strategy="most_frequent")), ("onehot", OneHotEncoder(handle_unknown="ignore"))]), categorical),
    ])
    est = build_estimator(spec["algorithm"], task, spec["hyperparameters"], spec["seed"])
    pipe = Pipeline([("prep", pre), ("model", est)])

    mlflow.set_tracking_uri(spec["tracking_uri"])
    mlflow.set_registry_uri(spec["tracking_uri"])
    experiment = mlflow.set_experiment(spec["experiment"])
    for tag, value in {"lakehouse.experiment_type": "machine_learning", "lakehouse.owner": spec["user"]}.items():
        if tag not in experiment.tags:
            mlflow.MlflowClient().set_experiment_tag(experiment.experiment_id, tag, value)
    mlflow.set_system_metrics_sampling_interval(1)
    mlflow.set_system_metrics_samples_before_logging(1)
    with mlflow.start_run(run_name=spec["run_name"], log_system_metrics=True) as run:
        mlflow.set_tags({"mlflow.source.name": f"warehouse:{spec['table']}", "mlflow.source.type": "JOB", "mlflow.user": spec["user"],
                         "lakehouse.table": spec["table"], "lakehouse.engine": spec["engine"], "lakehouse.task": task})
        mlflow.log_input(mlflow.data.from_pandas(df, source=WarehouseTableSource(spec["engine"], spec["table"]), name=spec["table"], targets=target), context="training")
        mlflow.log_params({"algorithm": spec["algorithm"], "task": task, "table": spec["table"], "target": target,
                           "features": ",".join(features), "n_train": len(X_tr), "n_test": len(X_te), "test_size": spec["test_size"],
                           "seed": spec["seed"], **{k: v for k, v in spec["hyperparameters"].items() if v not in (None, "")}})

        Xt_tr = pre.fit_transform(X_tr)
        Xt_te = pre.transform(X_te)
        est.fit(Xt_tr, y_tr)

        _log_curves(est, spec["algorithm"], task, Xt_tr, y_tr, Xt_te, y_te)
        pred_tr, pred_te = est.predict(Xt_tr), est.predict(Xt_te)
        if task == "regression":
            mlflow.log_metrics({
                "rmse": float(np.sqrt(mean_squared_error(y_te, pred_te))), "mae": float(mean_absolute_error(y_te, pred_te)),
                "r2": float(r2_score(y_te, pred_te)), "train_rmse": float(np.sqrt(mean_squared_error(y_tr, pred_tr))),
                "train_r2": float(r2_score(y_tr, pred_tr))})
        else:
            m = {"accuracy": accuracy_score(y_te, pred_te), "train_accuracy": accuracy_score(y_tr, pred_tr),
                 "f1_weighted": f1_score(y_te, pred_te, average="weighted", zero_division=0),
                 "precision_weighted": precision_score(y_te, pred_te, average="weighted", zero_division=0),
                 "recall_weighted": recall_score(y_te, pred_te, average="weighted", zero_division=0)}
            if hasattr(est, "predict_proba"):
                proba = est.predict_proba(Xt_te)
                labels = list(est.classes_)
                try:
                    m["log_loss"] = log_loss(y_te, proba, labels=labels)
                    if len(labels) == 2:
                        m["roc_auc"] = roc_auc_score(y_te == labels[1], proba[:, 1])
                except ValueError:
                    pass
            mlflow.log_metrics({k: float(v) for k, v in m.items()})

        _log_artifacts(pipe, est, pre, task, y_te, pred_te, X_te)
        sig_out = pipe.predict(X_tr.head(5))
        mlflow.sklearn.log_model(pipe, name="model", signature=infer_signature(X_tr, sig_out), input_example=X_tr.head(3),
                                 serialization_format="cloudpickle")
        return {"run_id": run.info.run_id, "experiment_id": run.info.experiment_id, "task": task}


def _log_curves(est, algorithm: str, task: str, Xtr, ytr, Xte, yte) -> None:
    """Per-step metrics so the run charts have a time axis: boosting stages or growing forests."""
    if algorithm == "gradient_boosting":
        stages = zip(est.staged_predict(Xtr), est.staged_predict(Xte))
        for step, (ptr, pte) in enumerate(stages, start=1):
            if task == "regression":
                mlflow.log_metrics({"train_rmse_by_stage": float(np.sqrt(mean_squared_error(ytr, ptr))),
                                    "test_rmse_by_stage": float(np.sqrt(mean_squared_error(yte, pte)))}, step=step)
            else:
                mlflow.log_metrics({"train_accuracy_by_stage": float(accuracy_score(ytr, ptr)),
                                    "test_accuracy_by_stage": float(accuracy_score(yte, pte))}, step=step)
    elif algorithm == "random_forest":
        scores = []
        probe = clone(est).set_params(warm_start=True)  # grows one tree at a time; the real estimator is already fitted
        for k in range(1, est.n_estimators + 1):
            probe.set_params(n_estimators=k)
            probe.fit(Xtr, ytr)
            p = probe.predict(Xte)
            scores.append(float(np.sqrt(mean_squared_error(yte, p))) if task == "regression" else float(accuracy_score(yte, p)))
        name = "test_rmse_by_trees" if task == "regression" else "test_accuracy_by_trees"
        for step, v in enumerate(scores, start=1):
            mlflow.log_metric(name, v, step=step)


def _log_artifacts(pipe, est, pre, task: str, y_te, pred_te, X_te) -> None:
    try:
        names = [n.split("__", 1)[-1] for n in pre.get_feature_names_out()]
    except Exception:
        names = []
    imp = getattr(est, "feature_importances_", None)
    if imp is None and hasattr(est, "coef_"):
        imp = np.abs(np.atleast_2d(est.coef_)).mean(axis=0)
    if imp is not None and len(names) == len(imp):
        mlflow.log_dict({n: float(v) for n, v in sorted(zip(names, imp), key=lambda kv: -kv[1])}, "feature_importance.json")
    sample = X_te.head(25).copy()
    sample["prediction"] = pred_te[:25]
    sample["actual"] = np.asarray(y_te)[:25]
    mlflow.log_text(sample.to_csv(index=False), "test_predictions.csv")

    fig, ax = plt.subplots(figsize=(5, 4), dpi=110)
    fig.patch.set_facecolor("#181d22")
    ax.set_facecolor("#181d22")
    if task == "regression":
        ax.scatter(y_te, pred_te, s=22, color="#5a97da")
        lo, hi = float(min(np.min(y_te), np.min(pred_te))), float(max(np.max(y_te), np.max(pred_te)))
        ax.plot([lo, hi], [lo, hi], color="#95a3b1", linewidth=1)
        ax.set_xlabel("actual")
        ax.set_ylabel("predicted")
        ax.set_title("Predicted vs actual (test set)")
    else:
        labels = sorted(set(map(str, y_te)) | set(map(str, pred_te)))
        grid = pd.crosstab(pd.Series(np.asarray(y_te).astype(str), name="actual"), pd.Series(np.asarray(pred_te).astype(str), name="predicted")).reindex(index=labels, columns=labels, fill_value=0)
        ax.imshow(grid.values, cmap="Blues")
        ax.set_xticks(range(len(labels)), labels, rotation=45, ha="right")
        ax.set_yticks(range(len(labels)), labels)
        for (i, j), v in np.ndenumerate(grid.values):
            ax.text(j, i, int(v), ha="center", va="center", color="#e7ecf0")
        ax.set_xlabel("predicted")
        ax.set_ylabel("actual")
        ax.set_title("Confusion matrix (test set)")
    for item in [ax.title, ax.xaxis.label, ax.yaxis.label, *ax.get_xticklabels(), *ax.get_yticklabels()]:
        item.set_color("#e7ecf0")
    for sp in ax.spines.values():
        sp.set_color("#2d363e")
    fig.tight_layout()
    mlflow.log_figure(fig, "test_predictions.png")
    plt.close(fig)


if __name__ == "__main__":
    out = main(json.loads(open(sys.argv[1]).read()))
    print(json.dumps(out))
