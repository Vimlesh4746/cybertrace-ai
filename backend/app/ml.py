"""Supervised ML pipeline: Geographic cell + future weekly window -> Low / Medium / High incident-risk class.

Prediction unit : (grid cell, ISO week).   Grid = 0.05 deg (~5.5 km) cells.
Label           : weekly incident COUNT of the cell in that week, binned with thresholds computed ONLY on the
                  training period (70th and 92nd percentile of train cell-week counts). Low <= t_low < Medium <= t_high < High.
                  Labels are derived from recorded historical incidents; no amounts are treated as "crime".
Features        : only information from weeks STRICTLY BEFORE the target week (lags, rolling/expanding means,
                  amount stats of past incidents, season, location, distance to train-period hotspots).
Split           : chronological 60 / 20 / 20 % of weeks (train / validation / test). Cell set + hotspots + thresholds
                  come from the training weeks only. Model selection uses validation; reported results use test.
"""
import os
import numpy as np
import pandas as pd
import joblib
from sklearn.linear_model import LogisticRegression
from sklearn.ensemble import RandomForestClassifier, HistGradientBoostingClassifier
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline
from sklearn.utils.class_weight import compute_sample_weight
from sklearn.metrics import (accuracy_score, precision_recall_fscore_support, roc_auc_score,
                             average_precision_score, confusion_matrix, f1_score)
try:
    from xgboost import XGBClassifier
    HAS_XGB = True
except Exception:  # pragma: no cover
    HAS_XGB = False

CELL = 0.05
CLASSES = ["Low", "Medium", "High"]
FEATURES = ["lag1", "lag2", "lag3", "lag4", "roll4", "hist_mean", "hist_total", "freq_trend", "amt_roll4",
            "weekofyear", "month", "lat", "lon", "dist_hotspot"]
FEATURE_HELP = {
    "lag1": "incidents in the cell 1 week earlier", "lag2": "incidents 2 weeks earlier", "lag3": "incidents 3 weeks earlier",
    "lag4": "incidents 4 weeks earlier", "roll4": "average weekly incidents over the previous 4 weeks",
    "hist_mean": "long-run average weekly incidents before the target week", "hist_total": "cumulative incidents before the target week",
    "freq_trend": "recent acceleration (last 2 weeks minus the 2 before)", "amt_roll4": "average withdrawal amount of incidents in previous 4 weeks",
    "weekofyear": "week of year (seasonality)", "month": "calendar month", "lat": "cell latitude", "lon": "cell longitude",
    "dist_hotspot": "distance (deg) to nearest historical top hotspot"}


def cell_ids(lat, lon):
    i = np.floor(np.asarray(lat, float) / CELL).astype(int); j = np.floor(np.asarray(lon, float) / CELL).astype(int)
    return np.array([f"C{a}_{b}" for a, b in zip(i, j)])


def cell_center(cid):
    a, b = cid[1:].split("_")
    return (int(a) + .5) * CELL, (int(b) + .5) * CELL


def prep(df):
    """df needs ts, lat, lon, amount -> adds cell, week."""
    d = df.copy()
    d["ts"] = pd.to_datetime(d["ts"])
    d["cell"] = cell_ids(d["lat"], d["lon"])
    d["week"] = d["ts"].dt.to_period("W").dt.start_time
    return d


def build_panel(d, cells, weeks, hotspots):
    g = d[d.cell.isin(cells)].groupby(["cell", "week"]).agg(n=("amount", "size"), amt=("amount", "sum")).reset_index()
    idx = pd.MultiIndex.from_product([list(cells), list(weeks)], names=["cell", "week"])
    p = g.set_index(["cell", "week"]).reindex(idx, fill_value=0).reset_index().sort_values(["cell", "week"]).reset_index(drop=True)
    gb = p.groupby("cell")
    for k in range(1, 5):
        p[f"lag{k}"] = gb["n"].shift(k).fillna(0)
        p[f"alag{k}"] = gb["amt"].shift(k).fillna(0)
    p["roll4"] = p[["lag1", "lag2", "lag3", "lag4"]].mean(axis=1)
    p["hist_mean"] = gb["n"].transform(lambda s: s.shift(1).expanding().mean()).fillna(0)
    p["hist_total"] = gb["n"].transform(lambda s: s.shift(1).cumsum()).fillna(0)
    p["freq_trend"] = p.lag1 + p.lag2 - p.lag3 - p.lag4
    p["amt_roll4"] = p[["alag1", "alag2", "alag3", "alag4"]].sum(axis=1) / p[["lag1", "lag2", "lag3", "lag4"]].sum(axis=1).clip(lower=1)
    p["weekofyear"] = p.week.dt.isocalendar().week.astype(int)
    p["month"] = p.week.dt.month
    cc = np.array([cell_center(c) for c in p.cell]) if len(p) else np.zeros((0, 2))
    p["lat"], p["lon"] = cc[:, 0], cc[:, 1]
    if hotspots:
        hc = np.array([cell_center(h) for h in hotspots])
        p["dist_hotspot"] = np.sqrt((p.lat.values[:, None] - hc[:, 0]) ** 2 + (p.lon.values[:, None] - hc[:, 1]) ** 2).min(axis=1)
    else:
        p["dist_hotspot"] = 0.0
    return p


def label(n, t_low, t_high):
    n = np.asarray(n)
    return np.where(n <= t_low, 0, np.where(n <= t_high, 1, 2))


class XGBWrap:
    def __init__(self, **kw): self.kw = kw
    def fit(self, X, y, sample_weight=None):
        self.classes_ = np.unique(y); m = {c: i for i, c in enumerate(self.classes_)}
        self.m_ = XGBClassifier(**self.kw).fit(X, np.array([m[v] for v in y]), sample_weight=sample_weight); return self
    def predict_proba(self, X): return self.m_.predict_proba(X)


def proba_full(model, X):
    P = model.predict_proba(X); out = np.zeros((len(X), 3))
    for i, c in enumerate(model.classes_): out[:, int(c)] = P[:, i]
    return out


def _ece(p, y, bins=10):
    e = 0.0; edges = np.linspace(0, 1, bins + 1)
    for a, b in zip(edges[:-1], edges[1:]):
        m = (p >= a) & ((p < b) | (b == 1))
        if m.sum(): e += m.mean() * abs(p[m].mean() - y[m].mean())
    return float(e)


def evaluate(model, panel, k=5):
    X = panel[FEATURES].values; y = panel["y"].values
    P = proba_full(model, X); pred = P.argmax(1)
    pr, rc, f1, _ = precision_recall_fscore_support(y, pred, labels=[0, 1, 2], zero_division=0)
    m = dict(n=int(len(y)), accuracy=float(accuracy_score(y, pred)), precision_macro=float(pr.mean()), recall_macro=float(rc.mean()),
             f1_macro=float(f1.mean()), per_class={c: dict(precision=float(pr[i]), recall=float(rc[i]), f1=float(f1[i]), support=int((y == i).sum())) for i, c in enumerate(CLASSES)})
    try: m["roc_auc_ovr"] = float(roc_auc_score(y, P, multi_class="ovr", average="macro", labels=[0, 1, 2]))
    except Exception: m["roc_auc_ovr"] = None
    aps = [average_precision_score(y == c, P[:, c]) for c in range(3) if (y == c).any()]
    m["pr_auc_macro"] = float(np.mean(aps)) if aps else None
    cm = confusion_matrix(y, pred, labels=[0, 1, 2]); m["confusion_matrix"] = cm.tolist()
    tp = cm[2, 2]; fn = cm[2].sum() - tp; fp = cm[:, 2].sum() - tp; tn = cm.sum() - tp - fn - fp
    m["high_fpr"] = float(fp / (fp + tn)) if fp + tn else None
    m["high_fnr"] = float(fn / (fn + tp)) if fn + tp else None
    m["brier"] = float(np.mean(((P - np.eye(3)[y]) ** 2).sum(1)))
    m["ece_high"] = _ece(P[:, 2], (y == 2).astype(float))
    # Top-K hotspot precision per week (fraction of the K highest-ranked cells that are truly High)
    tmp = panel[["week", "y", "roll4"]].copy(); tmp["ph"] = P[:, 2]
    prec, base, persist = [], [], []
    for _, g in tmp.groupby("week"):
        kk = min(k, len(g)); prec.append((g.sort_values("ph", ascending=False).head(kk).y == 2).mean())
        persist.append((g.sort_values("roll4", ascending=False).head(kk).y == 2).mean()); base.append((g.y == 2).mean())
    m["topk"] = dict(k=k, model_precision=float(np.mean(prec)), persistence_baseline_precision=float(np.mean(persist)), random_baseline_precision=float(np.mean(base)))
    tmp["pred_high"] = (pred == 2).astype(int); tmp["act_high"] = (y == 2).astype(int)
    m["series"] = [dict(week=str(w.date()), actual_high=int(g.act_high.sum()), predicted_high=int(g.pred_high.sum())) for w, g in tmp.groupby("week")]
    return m


def importance(model, algo):
    try:
        if algo == "logreg": v = np.abs(model[-1].coef_).mean(0)
        elif algo == "xgboost" and isinstance(model, XGBWrap): v = model.m_.feature_importances_
        else: v = model.feature_importances_
        v = np.asarray(v, float); v = v / (v.sum() or 1)
        return sorted([dict(feature=f, importance=float(i)) for f, i in zip(FEATURES, v)], key=lambda r: -r["importance"])
    except Exception:
        return []


def train_all(df, model_dir, run_id, seed=42, k=5):
    """df: columns ts, lat, lon, amount. Returns (shared_info, [results])."""
    d = prep(df)
    weeks = pd.date_range(d.week.min(), d.week.max(), freq="7D")
    if len(weeks) < 30: raise ValueError(f"Need at least 30 weeks of data for a chronological split; found {len(weeks)}.")
    n = len(weeks); a, b = int(n * .6), int(n * .8)
    w_tr, w_va, w_te = weeks[:a], weeks[a:b], weeks[b:]
    tr_inc = d[d.week <= w_tr[-1]]
    cells = sorted(tr_inc.cell.unique())
    top = tr_inc.cell.value_counts().head(5).index.tolist()
    panel = build_panel(d, cells, weeks, top)
    warm = weeks[4]  # first 4 weeks have incomplete lags
    tr_p = panel[(panel.week >= warm) & (panel.week <= w_tr[-1])].copy()
    t_low = float(np.quantile(tr_p.n, .70)); t_high = float(np.quantile(tr_p.n, .92))
    if t_high <= t_low: t_high = t_low + 1
    for p in (tr_p,): p["y"] = label(p.n, t_low, t_high)
    va_p = panel[panel.week.isin(w_va)].copy(); te_p = panel[panel.week.isin(w_te)].copy()
    va_p["y"] = label(va_p.n, t_low, t_high); te_p["y"] = label(te_p.n, t_low, t_high)
    if len(np.unique(tr_p.y)) < 2: raise ValueError("Training labels contain a single class; data cannot support this target.")
    dist = {s: {c: int((p.y == i).sum()) for i, c in enumerate(CLASSES)} for s, p in [("train", tr_p), ("validation", va_p), ("test", te_p)]}
    X, y = tr_p[FEATURES].values, tr_p.y.values
    sw = compute_sample_weight("balanced", y)
    covered = d[d.week.isin(w_te)]; coverage = float(covered.cell.isin(cells).mean()) if len(covered) else None
    shared = dict(cells=cells, hotspots=top, thresholds=dict(t_low=t_low, t_high=t_high), features=FEATURES,
                  feature_means=[float(v) for v in tr_p[FEATURES].mean().values], last_week=str(weeks[-1].date()),
                  splits=dict(train=[str(w_tr[0].date()), str(w_tr[-1].date())], validation=[str(w_va[0].date()), str(w_va[-1].date())],
                              test=[str(w_te[0].date()), str(w_te[-1].date())]), label_distribution=dist,
                  test_geographic_coverage=coverage, n_cells=len(cells))
    cands = []
    lr = make_pipeline(StandardScaler(), LogisticRegression(max_iter=2000, class_weight="balanced", C=1.0)).fit(X, y)
    cands.append(("logreg", "Logistic Regression", lr, dict(C=1.0, class_weight="balanced")))
    rf = RandomForestClassifier(n_estimators=300, min_samples_leaf=3, class_weight="balanced", random_state=seed, n_jobs=-1).fit(X, y)
    cands.append(("random_forest", "Random Forest", rf, dict(n_estimators=300, min_samples_leaf=3, class_weight="balanced")))
    best = None
    if HAS_XGB:
        for depth in (3, 5):
            for ne in (100, 250):
                kw = dict(n_estimators=ne, max_depth=depth, learning_rate=.08, subsample=.9, colsample_bytree=.9, random_state=seed, eval_metric="mlogloss", n_jobs=2)
                m = XGBWrap(**kw).fit(X, y, sample_weight=sw)
                f = f1_score(va_p.y, proba_full(m, va_p[FEATURES].values).argmax(1), average="macro", labels=[0, 1, 2], zero_division=0)
                if best is None or f > best[0]: best = (f, m, kw)
        cands.append(("xgboost", "XGBoost", best[1], dict(best[2], tuned_on="validation macro-F1 grid (depth x n_estimators)")))
    else:
        g = HistGradientBoostingClassifier(random_state=seed, class_weight="balanced").fit(X, y)
        cands.append(("gradient_boosting", "Gradient Boosting (xgboost not installed)", g, {}))
    results = []
    for algo, name, model, params in cands:
        val, test = evaluate(model, va_p, k), evaluate(model, te_p, k)
        path = os.path.join(model_dir, f"run{run_id}_{algo}.joblib")
        joblib.dump(dict(model=model, **shared, algo=algo), path)
        results.append(dict(algo=algo, name=name, params=params, path=path, val=val, test=test, importance=importance(model, algo)))
    return shared, results


def load(path): return joblib.load(path)


def explain(art, x):
    model = art["model"]; base = np.array(art["feature_means"]); p = proba_full(model, x)[0]; c = int(p.argmax()); out = []
    for i, f in enumerate(art["features"]):
        x2 = x.copy(); x2[0, i] = base[i]; c2 = proba_full(model, x2)[0][c]
        out.append(dict(feature=f, value=float(x[0, i]), contribution=float(p[c] - c2), meaning=FEATURE_HELP.get(f, "")))
    return sorted(out, key=lambda r: -abs(r["contribution"]))[:6]


def predict_cells(art, d, cells, target_week, with_explain=False):
    """d: prepped historical incidents. Predict class for each cell in target_week using only data before it."""
    target_week = pd.Timestamp(target_week).to_period("W").start_time
    start = d.week.min() if len(d) else target_week
    weeks = pd.date_range(min(start, target_week), max(d.week.max() if len(d) else target_week, target_week), freq="7D")
    d2 = d[d.week < target_week]
    p = build_panel(d2, cells, weeks, art["hotspots"]); p = p[p.week == target_week]
    X = p[FEATURES].values; P = proba_full(art["model"], X); res = []
    for i, (_, r) in enumerate(p.iterrows()):
        item = dict(cell_id=r.cell, lat=r.lat, lon=r.lon, risk=CLASSES[int(P[i].argmax())], probabilities={c: float(P[i][j]) for j, c in enumerate(CLASSES)},
                    confidence=float(P[i].max()))
        if with_explain: item["explanation"] = explain(art, X[i:i + 1])
        res.append(item)
    return res
