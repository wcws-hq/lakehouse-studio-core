# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The local classifier (`local`): a model trained on this workspace's reviewed documents, with no language model involved at prediction time.

Features are TF-IDF over words (1 to 2 grams) and characters (3 to 5 grams inside words), sublinear term frequency. The classifier is logistic regression or a linear SVM
whose scores are calibrated with a sigmoid (`algorithm`: `logreg`, `linear_svm`, or `auto`, which trains both and keeps the better cross-validated macro-F1). A multi-label
taxonomy trains one classifier per label (one-vs-rest). Every model is judged by out-of-fold predictions (stratified k-fold with k = min(5, smallest class), or leave-one-out
up to `LEAVE_ONE_OUT_MAX` examples), so the metrics describe documents the model had not seen, and its probabilities are checked with the expected calibration error.

Each trained version is a row in the store plus a joblib file `classifiers/<taxonomy id>/v<N>.joblib` under the Document Intelligence directory (path stored relative to it, written
to a temporary file and then linked into place so a reader never sees a partial file). joblib files are pickles: they are only ever loaded from that owner-only directory,
never from a path that leaves it, and are treated as trusted local state. A drift reference (training label mix, out-of-fold confidence, vocabulary coverage, text lengths) is
stored next to the metrics so `drift.drift_report` can compare live traffic with what the model was trained on.
"""
import hashlib
import os
import re
import tempfile
import threading
import warnings
from collections import Counter, OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from app.docintel.classify.taxonomy import flatten
from app.docintel.errors import DocIntelError
from app.docintel.interfaces import ClassifierOutput, RunContext, to_thread
from app.docintel.models import ClassifyOptions, Taxonomy
from app.stores import docintel as store

CLASSIFIER_DIR = "classifiers"
MODEL_FORMAT = "docintel.classifier-model/1"
ALGORITHMS = ("auto", "logreg", "linear_svm")
SEED = 42
MIN_PER_LABEL = 2  # a label with fewer reviewed examples cannot be learned or cross-validated
SVM_MIN_PER_LABEL = 3  # sigmoid calibration needs at least two examples per label in every training fold
LEAVE_ONE_OUT_MAX = 20
SAGA_ABOVE = 2000  # examples; lbfgs below, saga above
MAX_CACHED_MODELS = 6
_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_loaded: OrderedDict[tuple[str, int, int], "Loaded"] = OrderedDict()
_loaded_lock = threading.Lock()


# ---------------------------------------------------------------- training data

@dataclass
class Dataset:
    texts: list[str]
    targets: list[list[str]]  # labels of each example (one for a single-label taxonomy)
    classes: list[str]  # sorted; the integer class of the estimator is the index here
    counts: dict[str, int]
    skipped: dict[str, Any]
    dataset_hash: str
    unknown_label: str | None  # the "unknown" label when it is learned as a class of its own


def _no_data(counts: Counter[str], needed: int) -> DocIntelError:
    ok = sum(1 for c in counts.values() if c >= MIN_PER_LABEL)
    seen = ", ".join(f"{label} {n}" for label, n in counts.most_common(6)) or "no reviewed examples at all"
    return DocIntelError("no_training_data", f"Training needs at least {needed} labels with {MIN_PER_LABEL} or more reviewed examples each. So far: {seen}. "
                         "Accept or correct labels in the review queue, or add labelled examples, then train again.",
                         details={"label_counts": dict(counts), "labels_with_enough_examples": ok, "needed_labels": needed, "min_examples_per_label": MIN_PER_LABEL})


def prepare(examples: list[dict[str, Any]], taxonomy: Taxonomy) -> Dataset:
    """Reviewed examples as training data for this taxonomy. Examples are skipped (and counted) when their label is no longer in the taxonomy, when a single-label example has
    several labels, or when they have no text; labels with fewer than `MIN_PER_LABEL` examples are left out. Raises `no_training_data` when fewer than two labels remain."""
    leaves = {leaf.path for leaf in flatten(taxonomy)}
    unknown = taxonomy.unknown.label if taxonomy.unknown.mode == "label" else None
    valid = leaves | ({unknown} if unknown else set())
    multi = taxonomy.multi_label
    skipped: dict[str, Any] = {"unknown_label": 0, "ambiguous": 0, "empty": 0, "rare_labels": []}
    rows: list[tuple[str, str, list[str]]] = []
    for ex in examples:
        text = (ex.get("text") or "").strip()
        given = list(dict.fromkeys(ex["labels"]))
        keep = [x for x in given if x in valid]
        if not text or (not given and not multi):
            skipped["empty"] += 1
        elif given and not keep:
            skipped["unknown_label"] += 1
        elif len(keep) > 1 and not multi:
            skipped["ambiguous"] += 1
        else:
            rows.append((ex["text_hash"], text, keep))
    counts = Counter(x for _, _, keep in rows for x in keep)
    rare = sorted(x for x, n in counts.items() if n < MIN_PER_LABEL)
    if rare:
        skipped["rare_labels"] = rare
        rows = [(h, t, [x for x in keep if x not in rare]) for h, t, keep in rows]
        if not multi:
            rows = [r for r in rows if r[2]]
    kept = Counter(x for _, _, keep in rows for x in keep)
    if len(kept) < 2:
        raise _no_data(counts, 2)
    digest = hashlib.sha256("\n".join(f"{h}:{','.join(sorted(keep))}" for h, _, keep in sorted(rows)).encode()).hexdigest()
    return Dataset(texts=[t for _, t, _ in rows], targets=[keep for _, _, keep in rows], classes=sorted(kept), counts=dict(kept), skipped=skipped, dataset_hash=digest,
                   unknown_label=unknown if unknown in kept else None)


# ---------------------------------------------------------------- estimators

def _features(n: int) -> Any:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.pipeline import FeatureUnion

    min_df = 1 if n < 100 else 2
    return FeatureUnion([
        ("word", TfidfVectorizer(analyzer="word", ngram_range=(1, 2), sublinear_tf=True, min_df=min_df, max_features=200_000, strip_accents="unicode")),
        ("char", TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True, min_df=min_df, max_features=300_000, strip_accents="unicode")),
    ])


def _estimator(algorithm: str, multi: bool, n: int, calibration_folds: int) -> Any:
    from sklearn.calibration import CalibratedClassifierCV
    from sklearn.linear_model import LogisticRegression
    from sklearn.multiclass import OneVsRestClassifier
    from sklearn.svm import LinearSVC

    if algorithm == "logreg":
        base: Any = LogisticRegression(C=10.0, solver="saga" if n > SAGA_ABOVE else "lbfgs", class_weight="balanced", max_iter=1000, random_state=SEED)
    else:
        base = CalibratedClassifierCV(LinearSVC(C=1.0, class_weight="balanced", random_state=SEED), method="sigmoid", cv=calibration_folds)
    return OneVsRestClassifier(base) if multi else base


def _calibration_folds(target: np.ndarray, multi: bool) -> int:
    counts = target.sum(axis=0) if multi else np.bincount(target)
    counts = counts[counts > 0]
    return max(2, min(3, int(counts.min()))) if counts.size else 2


def _target(data: Dataset, multi: bool) -> np.ndarray:
    index = {c: i for i, c in enumerate(data.classes)}
    if multi:
        y = np.zeros((len(data.texts), len(data.classes)), dtype=int)
        for r, keep in enumerate(data.targets):
            for x in keep:
                y[r, index[x]] = 1
        return y
    return np.array([index[keep[0]] for keep in data.targets], dtype=int)


def _folds(y: np.ndarray, multi: bool) -> tuple[str, list[tuple[np.ndarray, np.ndarray]]]:
    from sklearn.model_selection import KFold, LeaveOneOut, StratifiedKFold

    n = len(y)
    if n <= LEAVE_ONE_OUT_MAX:
        return "leave_one_out", list(LeaveOneOut().split(np.zeros(n)))
    if multi:
        return "kfold", list(KFold(n_splits=min(5, max(2, n // 4)), shuffle=True, random_state=SEED).split(np.zeros(n)))
    k = min(5, int(np.bincount(y).min()))
    return "stratified_kfold", list(StratifiedKFold(n_splits=k, shuffle=True, random_state=SEED).split(np.zeros(n), y))


def _coverage(word_vectorizer: Any, texts: list[str]) -> float:
    """Mean share of a text's words that the model's vocabulary knows (texts without words are left out); 0 when nothing could be measured."""
    vocab = word_vectorizer.vocabulary_
    pre, tok = word_vectorizer.build_preprocessor(), word_vectorizer.build_tokenizer()
    shares = []
    for t in texts:
        words = tok(pre(t))
        if words:
            shares.append(sum(1 for w in words if w in vocab) / len(words))
    return float(np.mean(shares)) if shares else 0.0


# ---------------------------------------------------------------- evaluation

def calibration(confidence: np.ndarray, hit: np.ndarray, bins: int = 10) -> tuple[float, list[dict[str, float]]]:
    """Expected calibration error and the reliability bins: `confidence` in 0..1, `hit` 1 where the prediction was right (or the label was present). Empty bins are omitted."""
    if confidence.size == 0:
        return 0.0, []
    idx = np.minimum((confidence * bins).astype(int), bins - 1)
    ece, out = 0.0, []
    for b in range(bins):
        m = idx == b
        if m.any():
            conf, acc = float(confidence[m].mean()), float(hit[m].mean())
            ece += m.sum() / confidence.size * abs(acc - conf)
            out.append({"lo": round(b / bins, 2), "hi": round((b + 1) / bins, 2), "n": int(m.sum()), "confidence": round(conf, 4), "accuracy": round(acc, 4)})
    return round(ece, 4), out


def _per_label(classes: list[str], tp: np.ndarray, fp: np.ndarray, fn: np.ndarray) -> tuple[dict[str, dict[str, float]], float]:
    out: dict[str, dict[str, float]] = {}
    f1s = []
    for i, c in enumerate(classes):
        p = tp[i] / (tp[i] + fp[i]) if tp[i] + fp[i] else 0.0
        r = tp[i] / (tp[i] + fn[i]) if tp[i] + fn[i] else 0.0
        f1 = 2 * p * r / (p + r) if p + r else 0.0
        out[c] = {"precision": round(float(p), 4), "recall": round(float(r), 4), "f1": round(float(f1), 4), "support": int(tp[i] + fn[i])}
        f1s.append(f1)
    return out, float(np.mean(f1s))


def evaluate(oof: np.ndarray, y: np.ndarray, classes: list[str], multi: bool) -> dict[str, Any]:
    """Metrics of out-of-fold probabilities. Single label: accuracy of the top label, confusion rows = true, columns = predicted. Multi-label: a label is predicted at
    probability 0.5 or more, accuracy is the share of documents whose whole label set is right, and confusion[i][j] counts documents with true label i that got label j."""
    n, c = oof.shape
    if multi:
        pred = (oof >= 0.5).astype(int)
        tp, fp, fn = (pred & y).sum(axis=0), (pred & (1 - y)).sum(axis=0), ((1 - pred) & y).sum(axis=0)
        accuracy = float((pred == y).all(axis=1).mean())
        matrix = (y.T @ pred).astype(int)
        ece, bins = calibration(oof.ravel(), y.ravel().astype(float))
    else:
        top = oof.argmax(axis=1)
        pred = np.zeros_like(oof, dtype=int)
        pred[np.arange(n), top] = 1
        truth = np.zeros_like(pred)
        truth[np.arange(n), y] = 1
        tp, fp, fn = (pred & truth).sum(axis=0), (pred & (1 - truth)).sum(axis=0), ((1 - pred) & truth).sum(axis=0)
        accuracy = float((top == y).mean())
        matrix = np.zeros((c, c), dtype=int)
        np.add.at(matrix, (y, top), 1)
        ece, bins = calibration(oof.max(axis=1), (top == y).astype(float))
    per_label, macro = _per_label(classes, tp, fp, fn)
    return {"cv_accuracy": round(accuracy, 4), "cv_macro_f1": round(macro, 4), "per_label": per_label, "confusion": {"labels": classes, "matrix": matrix.tolist()},
            "ece": ece, "calibration": {"bins": bins}}


# ---------------------------------------------------------------- training

@dataclass
class TrainedModel:
    pipeline: Any
    classes: list[str]
    multi_label: bool
    unknown_label: str | None
    algorithm: str
    metrics: dict[str, Any]
    reference: dict[str, Any]
    n_examples: int


def fit(taxonomy: Taxonomy, examples: list[dict[str, Any]], algorithm: str = "auto") -> TrainedModel:
    """Trains, cross-validates and returns a model (blocking: run it in a thread). Nothing is stored here."""
    import sklearn
    from sklearn.exceptions import ConvergenceWarning
    from sklearn.pipeline import Pipeline

    if algorithm not in ALGORITHMS:
        raise DocIntelError("invalid_input", f"Unknown algorithm '{algorithm}'. Use one of: {', '.join(ALGORITHMS)}")
    data = prepare(examples, taxonomy)
    multi = taxonomy.multi_label
    n = len(data.texts)
    smallest = min(data.counts.values())
    if algorithm == "linear_svm" and smallest < SVM_MIN_PER_LABEL:
        raise DocIntelError("no_training_data", f"A linear SVM needs {SVM_MIN_PER_LABEL} reviewed examples for every label to calibrate its probabilities, and the smallest label has "
                            f"{smallest}. Use logreg (or auto) for now.", details={"label_counts": data.counts, "min_examples_per_label": SVM_MIN_PER_LABEL})
    algos = ["logreg", "linear_svm"] if algorithm == "auto" and smallest >= SVM_MIN_PER_LABEL else ["logreg"] if algorithm == "auto" else [algorithm]
    y = _target(data, multi)
    method, folds = _folds(y, multi)
    c = len(data.classes)
    oof = {a: np.zeros((n, c)) for a in algos}
    failed: dict[str, str] = {}
    coverage: list[float] = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ConvergenceWarning)
        for train, test in folds:
            features = _features(len(train))
            x_train = features.fit_transform([data.texts[i] for i in train])
            test_texts = [data.texts[i] for i in test]
            x_test = features.transform(test_texts)
            coverage.append(_coverage(features.transformer_list[0][1], test_texts))
            for a in [a for a in algos if a not in failed]:
                try:
                    est = _estimator(a, multi, len(train), _calibration_folds(y[train], multi))
                    est.fit(x_train, y[train])
                    oof[a][np.ix_(test, est.classes_)] = est.predict_proba(x_test)
                except ValueError as e:
                    failed[a] = str(e)[:300]
        alive = [a for a in algos if a not in failed]
        if not alive:
            raise DocIntelError("no_training_data", "The reviewed examples could not be used to train a model: " + "; ".join(f"{a}: {m}" for a, m in failed.items()),
                                details={"failed": failed, "label_counts": data.counts})
        scored = {a: evaluate(oof[a], y, data.classes, multi) for a in alive}
        # the better macro-F1 wins; within 0.02 of it the better calibrated model (lower ECE) does, then the simpler one
        top_f1 = max(scored[a]["cv_macro_f1"] for a in alive)
        best = min((a for a in alive if scored[a]["cv_macro_f1"] >= top_f1 - 0.02), key=lambda a: (scored[a]["ece"], a != "logreg"))
        pipeline = Pipeline([("features", _features(n)), ("clf", _estimator(best, multi, n, _calibration_folds(y, multi)))])
        pipeline.fit(data.texts, y)
    metrics = {**scored[best], "cv_folds": len(folds), "cv_method": method, "n_examples": n, "multi_label": multi, "algorithm": best, "seed": SEED, "dataset_hash": data.dataset_hash,
               "candidates": {a: {k: scored[a][k] for k in ("cv_accuracy", "cv_macro_f1", "ece")} for a in alive}, "label_counts": data.counts, "skipped": data.skipped,
               "libraries": {"scikit-learn": sklearn.__version__}}
    if failed:
        metrics["failed_candidates"] = failed
    top = oof[best].max(axis=1)
    lengths = np.array([len(t) for t in data.texts])
    assignments = Counter(x for keep in data.targets for x in keep)
    total = sum(assignments.values())
    reference = {"n_examples": n, "label_distribution": {k: round(v / total, 6) for k, v in sorted(assignments.items())}, "mean_top_confidence": round(float(top.mean()), 4),
                 "min_confidence": taxonomy.unknown.min_confidence, "low_confidence_share": round(float((top < taxonomy.unknown.min_confidence).mean()), 4),
                 "vocabulary_coverage": round(float(np.mean(coverage)), 4),
                 "text_chars": {"mean": int(lengths.mean()), "p50": int(np.percentile(lengths, 50)), "p90": int(np.percentile(lengths, 90))}}
    return TrainedModel(pipeline=pipeline, classes=data.classes, multi_label=multi, unknown_label=data.unknown_label, algorithm=best, metrics=metrics, reference=reference, n_examples=n)


# ---------------------------------------------------------------- files

def _directory() -> Path:
    return store.root() / CLASSIFIER_DIR


def save(taxonomy_id: str, taxonomy_version: str | None, model: TrainedModel, user: str, active: bool) -> dict[str, Any]:
    """Writes the model file and its store row (a new version), returning the row. The file is written to a temporary name and hard-linked to `v<N>.joblib`, which fails rather
    than replaces if another process took that number first; the stored path is what matters, so a gap or a different N in the name is harmless."""
    import joblib
    import sklearn

    if not _ID.match(taxonomy_id):
        raise DocIntelError("invalid_input", f"'{taxonomy_id}' is not a stored taxonomy id, so a model cannot be saved for it")
    folder = _directory() / taxonomy_id
    folder.mkdir(parents=True, exist_ok=True)
    payload = {"format": MODEL_FORMAT, "pipeline": model.pipeline, "classes": model.classes, "multi_label": model.multi_label, "unknown_label": model.unknown_label,
               "algorithm": model.algorithm, "seed": SEED, "scikit_learn": sklearn.__version__, "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    fd, tmp_name = tempfile.mkstemp(dir=folder, prefix=".tmp-", suffix=".joblib")
    os.close(fd)
    tmp = Path(tmp_name)
    final: Path | None = None
    try:
        joblib.dump(payload, tmp, compress=3)
        n = max((m["version"] for m in store.list_classifier_models(taxonomy_id)), default=0) + 1
        while final is None:
            try:
                os.link(tmp, folder / f"v{n}.joblib")
                final = folder / f"v{n}.joblib"
            except FileExistsError:
                n += 1
        rel = f"{CLASSIFIER_DIR}/{taxonomy_id}/{final.name}"
        try:
            return store.save_classifier_model(taxonomy_id, taxonomy_version, model.algorithm, model.classes, model.n_examples, model.metrics, model.reference, rel, user, active)
        except BaseException:
            final.unlink(missing_ok=True)
            raise
    finally:
        tmp.unlink(missing_ok=True)


@dataclass
class Loaded:
    version: int
    pipeline: Any
    classes: list[str]
    multi_label: bool
    unknown_label: str | None
    algorithm: str
    word_vectorizer: Any


def model_file(record: dict[str, Any]) -> Path:
    """The model file of a stored row, refusing anything outside `<docintel dir>/classifiers`."""
    try:
        path = store.abs_path(record.get("path"))
    except ValueError:
        path = None
    base = _directory().resolve()
    if path is None or base not in path.parents or path.suffix != ".joblib":
        raise DocIntelError("model_unavailable", f"Version {record.get('version')} of the trained classifier points outside the classifier directory and is not loaded")
    if not path.is_file():
        raise DocIntelError("model_unavailable", f"The file of trained classifier version {record.get('version')} is missing. Train the classifier again")
    return path


def load(record: dict[str, Any]) -> Loaded:
    """The fitted model of a stored row (a few are kept in memory). Blocking."""
    import joblib

    path = model_file(record)
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _loaded_lock:
        hit = _loaded.get(key)
        if hit:
            _loaded.move_to_end(key)
            return hit
    payload = joblib.load(path)
    if payload.get("format") != MODEL_FORMAT:
        raise DocIntelError("model_unavailable", f"Trained classifier version {record['version']} was saved in an unknown format ({payload.get('format')}). Train it again")
    pipe = payload["pipeline"]
    out = Loaded(version=record["version"], pipeline=pipe, classes=list(payload["classes"]), multi_label=bool(payload["multi_label"]), unknown_label=payload["unknown_label"],
                 algorithm=payload["algorithm"], word_vectorizer=pipe.named_steps["features"].transformer_list[0][1])
    with _loaded_lock:
        _loaded[key] = out
        while len(_loaded) > MAX_CACHED_MODELS:
            _loaded.popitem(last=False)
    return out


def coverage(model: Loaded, texts: list[str]) -> float:
    """How well the model's vocabulary covers `texts` (see `_coverage`). Blocking."""
    return _coverage(model.word_vectorizer, texts)


def predict(model: Loaded, text: str) -> tuple[dict[str, float], float]:
    """(probability by class, vocabulary coverage of the text). Blocking."""
    from sklearn.exceptions import ConvergenceWarning

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ConvergenceWarning)
        proba = model.pipeline.predict_proba([text])[0]
    return {model.classes[int(k)]: float(p) for k, p in zip(model.pipeline.classes_, proba)}, _coverage(model.word_vectorizer, [text])


class LocalClassifier:
    id = "local"
    label = "Trained local model"
    version = "1.0.0"
    needs_model = False
    trainable = True

    def ready(self, taxonomy_id: str | None, taxonomy: Taxonomy, ctx: RunContext) -> tuple[bool, str]:
        if not taxonomy_id:
            return False, "A trained classifier belongs to a stored taxonomy; this taxonomy was given inline"
        record = store.active_classifier_model(taxonomy_id)
        if record is None:
            return False, "No classifier has been trained for this taxonomy yet. Review some documents and train one"
        accuracy = float(record["metrics"].get("cv_accuracy", 0.0))
        if accuracy < taxonomy.engine.min_cv_accuracy:
            return False, f"The active classifier (version {record['version']}) scored {accuracy:.0%} in cross-validation, below the {taxonomy.engine.min_cv_accuracy:.0%} this taxonomy requires"
        if bool(record["metrics"].get("multi_label")) != taxonomy.multi_label:
            return False, f"The active classifier (version {record['version']}) was trained for a {'multi' if not taxonomy.multi_label else 'single'}-label taxonomy. Train it again"
        if not set(record["labels"]) & {leaf.path for leaf in flatten(taxonomy)}:
            return False, f"None of the labels of classifier version {record['version']} exist in this taxonomy version. Train it again"
        try:
            model_file(record)
        except DocIntelError as e:
            return False, e.message
        return True, ""

    async def classify(self, text: str, taxonomy: Taxonomy, taxonomy_id: str | None, options: ClassifyOptions, ctx: RunContext) -> ClassifierOutput:
        ok, why = self.ready(taxonomy_id, taxonomy, ctx)
        if not ok:
            raise DocIntelError("model_unavailable", why)
        record = store.active_classifier_model(taxonomy_id or "")
        assert record is not None
        model = await to_thread(load, record)
        by_class, vocab = await to_thread(predict, model, text)
        leaves = {leaf.path for leaf in flatten(taxonomy)}
        scores = {path: round(by_class.get(path, 0.0), 6) for path in leaves}
        details: dict[str, Any] = {"model_version": model.version, "algorithm": model.algorithm, "vocabulary_coverage": round(vocab, 4)}
        if model.unknown_label and model.unknown_label in by_class:
            details["unknown_mass"] = round(by_class[model.unknown_label], 6)
        gone = sorted(c for c in by_class if c not in leaves and c != model.unknown_label)
        if gone:
            details["labels_not_in_taxonomy"] = gone
        missing = sorted(leaves - set(model.classes))
        if missing:
            details["labels_unknown_to_model"] = missing
        return ClassifierOutput(scores=scores, model=f"local-v{model.version}", details=details)
