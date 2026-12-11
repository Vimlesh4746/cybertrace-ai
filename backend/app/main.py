import os, io, json, time, hmac, hashlib, secrets, shutil, uuid, threading
from datetime import datetime
from collections import defaultdict
import numpy as np
import pandas as pd
from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, BackgroundTasks, Request, Query
from fastapi.responses import StreamingResponse, FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from .db import Base, engine, SessionLocal, DATA, BASE
from .models import *
from . import ml

Base.metadata.create_all(engine)
app = FastAPI(title="CYBERTRACE AI", version="1.0", description="Financial cybercrime intelligence & cash-withdrawal location forecasting. Aggregate analytics only.")

# ---------------------------------------------------------------- security helpers
_sf = os.path.join(DATA, ".secret")
if not os.getenv("SECRET_KEY") and not os.path.exists(_sf):
    open(_sf, "w").write(secrets.token_hex(32))
SECRET = os.getenv("SECRET_KEY") or open(_sf).read()
REVOKED = set()
PERMS = {"super_admin": {"*"},
         "org_admin": {"view", "predict", "upload", "train", "publish", "manage_users", "report", "case_edit", "audit"},
         "data_scientist": {"view", "upload", "train", "report"},
         "analyst": {"view", "predict", "report", "case_edit"},
         "viewer": {"view"}}
ROLES = list(PERMS)


def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(8)
    return f"{salt}${hashlib.pbkdf2_hmac('sha256', pw.encode(), salt.encode(), 120000).hex()}"


def check_pw(pw, stored):
    salt, h = stored.split("$"); return hmac.compare_digest(hash_pw(pw, salt).split("$")[1], h)


def make_token(uid):
    body = f"{uid}.{int(time.time()) + 8 * 3600}"
    return f"{body}.{hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()}"


def parse_token(t):
    try:
        uid, exp, sig = t.split(".")
        ok = hmac.compare_digest(sig, hmac.new(SECRET.encode(), f"{uid}.{exp}".encode(), hashlib.sha256).hexdigest())
        return int(uid) if ok and int(exp) > time.time() and t not in REVOKED else None
    except Exception:
        return None


def get_db():
    db = SessionLocal()
    try: yield db
    finally: db.close()


def current_user(request: Request, db: Session = Depends(get_db)):
    h = request.headers.get("authorization", "")
    uid = parse_token(h[7:]) if h.startswith("Bearer ") else None
    u = db.get(User, uid) if uid else None
    if not u or not u.active: raise HTTPException(401, "Not authenticated")
    return u


def need(p):
    def dep(u: User = Depends(current_user)):
        s = PERMS.get(u.role, set())
        if "*" not in s and p not in s: raise HTTPException(403, f"Role '{u.role}' lacks permission '{p}'")
        return u
    return dep


def audit(db, u, action, detail=""):
    db.add(AuditLog(org_id=u.org_id, user_id=u.id, email=u.email, action=action, detail=detail)); db.commit()


def notify(db, org_id, kind, msg):
    db.add(Notification(org_id=org_id, kind=kind, message=msg)); db.commit()


_hits = defaultdict(list)
LIMIT = int(os.getenv("RATE_LIMIT", "600"))


@app.middleware("http")
async def limiter(request: Request, call_next):
    if request.url.path.startswith("/api"):
        ip = request.client.host if request.client else "x"
        login = request.url.path == "/api/auth/login"
        key = (ip, "login" if login else "all"); now = time.time()
        _hits[key] = [t for t in _hits[key] if now - t < 60]
        if len(_hits[key]) >= (20 if login else LIMIT):
            return JSONResponse({"detail": "Rate limit exceeded"}, status_code=429)
        _hits[key].append(now)
    return await call_next(request)


# ---------------------------------------------------------------- schemas
class RegisterIn(BaseModel):
    name: str; email: str; password: str; organization: str


class LoginIn(BaseModel):
    email: str; password: str


class TrainIn(BaseModel):
    dataset_id: int | None = None


class PredictIn(BaseModel):
    lat: float | None = None; lon: float | None = None; cell_id: str | None = None
    date: str; model_id: int | None = None; save: bool = True


class CaseIn(BaseModel):
    title: str; category: str = "Unspecified"; region: str = ""; cell_id: str = ""


class NoteIn(BaseModel):
    text: str


class ReportIn(BaseModel):
    kind: str = "pdf"


# ---------------------------------------------------------------- auth
@app.get("/api/health")
def health(db: Session = Depends(get_db)):
    db.execute(text("select 1")); return {"status": "ok", "time": datetime.utcnow().isoformat(), "xgboost": ml.HAS_XGB}


@app.post("/api/auth/register")
def register(b: RegisterIn, db: Session = Depends(get_db)):
    if "@" not in b.email or len(b.password) < 8: raise HTTPException(422, "Valid email and password of 8+ characters required")
    if db.query(User).filter_by(email=b.email.lower()).first(): raise HTTPException(409, "Email already registered")
    if db.query(Organization).filter_by(name=b.organization).first(): raise HTTPException(409, "Organization name taken")
    org = Organization(name=b.organization); db.add(org); db.flush()
    u = User(org_id=org.id, email=b.email.lower(), name=b.name, role="org_admin", pw_hash=hash_pw(b.password)); db.add(u); db.commit()
    audit(db, u, "register", f"new organization {org.name}")
    return {"token": make_token(u.id), "user": udict(u, db)}


def udict(u, db):
    o = db.get(Organization, u.org_id)
    return dict(id=u.id, email=u.email, name=u.name, role=u.role, org_id=u.org_id, org=o.name if o else None, permissions=sorted(PERMS[u.role]))


@app.post("/api/auth/login")
def login(b: LoginIn, db: Session = Depends(get_db)):
    u = db.query(User).filter_by(email=b.email.lower()).first()
    if not u or not u.active or not check_pw(b.password, u.pw_hash): raise HTTPException(401, "Invalid credentials")
    audit(db, u, "login"); return {"token": make_token(u.id), "user": udict(u, db)}


@app.post("/api/auth/logout")
def logout(request: Request, u: User = Depends(current_user), db: Session = Depends(get_db)):
    REVOKED.add(request.headers["authorization"][7:]); audit(db, u, "logout"); return {"ok": True}


@app.get("/api/auth/me")
def me(u: User = Depends(current_user), db: Session = Depends(get_db)): return udict(u, db)


# ---------------------------------------------------------------- data helpers
def inc_query(db, org_id, start=None, end=None, bank=None):
    q = db.query(Incident).filter(Incident.org_id == org_id)
    if start: q = q.filter(Incident.ts >= pd.Timestamp(start))
    if end: q = q.filter(Incident.ts <= pd.Timestamp(end) + pd.Timedelta(days=1))
    if bank: q = q.filter(Incident.bank_id == bank)
    return q


def inc_df(db, org_id, start=None, end=None, bank=None):
    rows = inc_query(db, org_id, start, end, bank).with_entities(Incident.id, Incident.ts, Incident.amount, Incident.bank_id, Incident.lat, Incident.lon,
                                                                  Incident.cell_id, Incident.location, Incident.incident_type, Incident.complaint_id, Incident.transaction_id).all()
    return pd.DataFrame(rows, columns=["id", "ts", "amount", "bank_id", "lat", "lon", "cell_id", "location", "incident_type", "complaint_id", "transaction_id"])


def champion(db, org_id, model_id=None):
    q = db.query(ModelVersion).filter_by(org_id=org_id)
    mv = db.get(ModelVersion, model_id) if model_id else q.filter_by(is_champion=True).first()
    if mv and mv.org_id != org_id: mv = None
    return mv


_art_cache = {}


def artifact(mv):
    if mv.id not in _art_cache: _art_cache[mv.id] = ml.load(mv.artifact_path)
    return _art_cache[mv.id]


_fc_cache = {}


def forecast_all(db, org_id, mv, week=None):
    """Predict every trained cell for `week` (default: week after the last data)."""
    art = artifact(mv); n = db.query(func.count(Incident.id)).filter_by(org_id=org_id).scalar()
    d = ml.prep(inc_df(db, org_id)[["ts", "lat", "lon", "amount"]]) if n else None
    if d is None or d.empty: return [], None
    week = pd.Timestamp(week) if week else d.week.max() + pd.Timedelta(days=7)
    week = week.to_period("W").start_time
    key = (mv.id, n, str(week))
    if key not in _fc_cache: _fc_cache[key] = ml.predict_cells(art, d, art["cells"], week)
    return _fc_cache[key], str(week.date())


# ---------------------------------------------------------------- datasets
ALIASES = {"transaction_id": ["transaction_id", "txn_id", "id"], "complaint_id": ["complaint_id", "complaint", "case_id"],
           "transaction_timestamp": ["transaction_timestamp", "timestamp", "datetime", "date_time", "date", "time"],
           "transaction_amount": ["transaction_amount", "amount", "withdrawal_amount"], "bank_id": ["bank_id", "bank"],
           "location": ["location", "city", "area", "region"], "latitude": ["latitude", "lat"], "longitude": ["longitude", "lon", "lng", "long"],
           "incident_type": ["incident_type", "type", "category"], "withdrawal_status": ["withdrawal_status", "status"]}
REQUIRED = ["transaction_timestamp", "transaction_amount", "latitude", "longitude"]


def read_any(path):
    ext = path.rsplit(".", 1)[-1].lower()
    if ext == "csv": return pd.read_csv(path)
    if ext in ("xlsx", "xls"): return pd.read_excel(path)
    if ext == "json":
        try: return pd.read_json(path)
        except ValueError: return pd.read_json(path, lines=True)
    raise HTTPException(415, "Unsupported file type")


def auto_map(cols):
    low = {c.lower().strip(): c for c in cols}; m = {}
    for k, al in ALIASES.items():
        for a in al:
            if a in low: m[k] = low[a]; break
    return m


def normalise(raw, mapping):
    m = pd.DataFrame({k: raw[v] for k, v in mapping.items() if v in raw.columns})
    for k in ALIASES:
        if k not in m: m[k] = None
    m["ts"] = pd.to_datetime(m.transaction_timestamp, errors="coerce")
    m["amount"] = pd.to_numeric(m.transaction_amount, errors="coerce")
    m["lat"] = pd.to_numeric(m.latitude, errors="coerce"); m["lon"] = pd.to_numeric(m.longitude, errors="coerce")
    return m


def quality_report(raw, mapping):
    missing_req = [k for k in REQUIRED if k not in mapping]
    rep = dict(total=int(len(raw)), columns=list(raw.columns), mapping=mapping, errors=[], warnings=[])
    if missing_req:
        rep["errors"].append(f"Required columns not mapped: {missing_req}"); rep["valid"] = 0; return rep
    m = normalise(raw, mapping)
    ok = m.ts.notna() & m.amount.notna() & (m.amount > 0) & m.lat.between(-90, 90) & m.lon.between(-180, 180)
    keycols = ["transaction_id"] if "transaction_id" in mapping else ["ts", "amount", "lat", "lon"]
    dup = m.duplicated(subset=keycols, keep="first")
    rep["missing_values"] = {c: int(raw[c].isna().sum()) for c in raw.columns if raw[c].isna().any()}
    rep["invalid"] = int((~ok).sum()); rep["duplicates"] = int(dup.sum()); rep["valid"] = int((ok & ~dup).sum())
    g = m[ok]
    if len(g):
        q1, q3 = g.amount.quantile([.25, .75]); iqr = q3 - q1
        rep["outliers_iqr"] = int(((g.amount < q1 - 1.5 * iqr) | (g.amount > q3 + 1.5 * iqr)).sum())
        rep["date_range"] = [str(g.ts.min().date()), str(g.ts.max().date())]; rep["weeks_covered"] = int((g.ts.max() - g.ts.min()).days // 7 + 1)
        rep["geo_bbox"] = [float(g.lat.min()), float(g.lon.min()), float(g.lat.max()), float(g.lon.max())]
        rep["distinct_cells"] = int(len(set(ml.cell_ids(g.lat, g.lon))))
    rep["labels_available"] = {k: (k in mapping) for k in ("incident_type", "withdrawal_status")}
    rep["note"] = ("No risk_label column is required: risk classes are derived from weekly incident counts per grid cell during training "
                   "(see ml.py). Labels are never invented from transaction amounts.")
    if rep["valid"] < 500: rep["warnings"].append("Fewer than 500 valid rows: models may not train reliably.")
    if rep.get("weeks_covered", 0) < 30: rep["errors"].append("Fewer than 30 weeks of coverage: chronological split not possible.")
    return rep


def ds_dict(d):
    return dict(id=d.id, name=d.name, filename=d.filename, status=d.status, quality=d.quality, mapping=d.mapping, n_imported=d.n_imported,
                synthetic=d.synthetic, created=d.created.isoformat())


@app.post("/api/datasets/upload")
async def upload(file: UploadFile = File(...), u: User = Depends(need("upload")), db: Session = Depends(get_db)):
    ext = (file.filename or "").rsplit(".", 1)[-1].lower()
    if ext not in ("csv", "xlsx", "xls", "json"): raise HTTPException(415, "Only CSV, Excel and JSON files are accepted")
    blob = await file.read()
    if len(blob) > 50 * 1024 * 1024: raise HTTPException(413, "File too large (50 MB max)")
    path = os.path.join(DATA, "uploads", f"{uuid.uuid4().hex}.{ext}"); open(path, "wb").write(blob)
    try:
        raw = read_any(path)
    except Exception as e:
        os.remove(path); raise HTTPException(422, f"Could not parse file: {e}")
    mapping = auto_map(raw.columns); rep = quality_report(raw, mapping)
    ds = Dataset(org_id=u.org_id, name=os.path.basename(file.filename), filename=os.path.basename(file.filename), path=path, quality=rep, mapping=mapping,
                 status="validated" if not rep["errors"] else "validation_failed", created_by=u.id)
    db.add(ds); db.commit(); audit(db, u, "dataset_upload", ds.name)
    if rep["errors"]: notify(db, u.org_id, "dataset_validation_failed", f"{ds.name}: {rep['errors'][0]}")
    return ds_dict(ds)


@app.post("/api/datasets/load-demo")
def load_demo(u: User = Depends(need("upload")), db: Session = Depends(get_db)):
    src = os.path.join(DATA, "demo_synthetic_dataset.csv")
    if not os.path.exists(src): raise HTTPException(404, "Demo file missing; run: python backend/app/datagen.py")
    path = os.path.join(DATA, "uploads", f"{uuid.uuid4().hex}.csv"); shutil.copy(src, path)
    raw = read_any(path); mapping = auto_map(raw.columns)
    ds = Dataset(org_id=u.org_id, name="SYNTHETIC demo dataset", filename="demo_synthetic_dataset.csv", path=path, quality=quality_report(raw, mapping),
                 mapping=mapping, status="validated", synthetic=True, created_by=u.id)
    db.add(ds); db.commit(); audit(db, u, "dataset_load_demo"); return ds_dict(ds)


def own_dataset(db, u, did):
    d = db.get(Dataset, did)
    if not d or d.org_id != u.org_id: raise HTTPException(404, "Dataset not found")
    return d


@app.get("/api/datasets")
def datasets(u: User = Depends(need("view")), db: Session = Depends(get_db)):
    return [ds_dict(d) for d in db.query(Dataset).filter_by(org_id=u.org_id).order_by(Dataset.id.desc())]


@app.get("/api/datasets/{did}")
def dataset(did: int, u: User = Depends(need("view")), db: Session = Depends(get_db)):
    d = own_dataset(db, u, did); out = ds_dict(d)
    try: out["preview"] = json.loads(read_any(d.path).head(10).to_json(orient="records", date_format="iso"))
    except Exception: out["preview"] = []
    return out


class MapIn(BaseModel):
    mapping: dict | None = None


@app.post("/api/datasets/{did}/validate")
def validate(did: int, b: MapIn | None = None, u: User = Depends(need("upload")), db: Session = Depends(get_db)):
    d = own_dataset(db, u, did); raw = read_any(d.path)
    mapping = (b.mapping if b and b.mapping else d.mapping) or auto_map(raw.columns)
    d.mapping = mapping; d.quality = quality_report(raw, mapping); d.status = "validated" if not d.quality["errors"] else "validation_failed"
    db.commit(); audit(db, u, "dataset_validate", d.name)
    if d.quality["errors"]: notify(db, u.org_id, "dataset_validation_failed", f"{d.name}: {d.quality['errors'][0]}")
    return ds_dict(d)


@app.post("/api/datasets/{did}/import")
def do_import(did: int, u: User = Depends(need("upload")), db: Session = Depends(get_db)):
    d = own_dataset(db, u, did)
    if d.status not in ("validated", "imported") or (d.quality or {}).get("errors"): raise HTTPException(422, "Dataset must pass validation first")
    if d.status == "imported": raise HTTPException(409, "Already imported")
    raw = read_any(d.path); m = normalise(raw, d.mapping)
    ok = m.ts.notna() & m.amount.notna() & (m.amount > 0) & m.lat.between(-90, 90) & m.lon.between(-180, 180)
    keycols = ["transaction_id"] if "transaction_id" in d.mapping else ["ts", "amount", "lat", "lon"]
    m = m[ok & ~m.duplicated(subset=keycols, keep="first")].copy()
    m["cell"] = ml.cell_ids(m.lat, m.lon)
    rows = []
    for r in m.itertuples():
        s = lambda v, dflt=None: dflt if v is None or (isinstance(v, float) and np.isnan(v)) else str(v)
        rows.append(dict(org_id=u.org_id, dataset_id=d.id, transaction_id=s(r.transaction_id), complaint_id=s(r.complaint_id), ts=r.ts.to_pydatetime(),
                         amount=float(r.amount), bank_id=s(r.bank_id, "UNKNOWN"), location=s(r.location, ""), lat=float(r.lat), lon=float(r.lon),
                         cell_id=r.cell, incident_type=s(r.incident_type, "Unspecified"), withdrawal_status=s(r.withdrawal_status, "Unspecified")))
    db.bulk_insert_mappings(Incident, rows); d.status = "imported"; d.n_imported = len(rows); db.commit()
    audit(db, u, "dataset_import", f"{d.name}: {len(rows)} rows"); notify(db, u.org_id, "dataset_import_completed", f"{d.name}: {len(rows)} records imported")
    _fc_cache.clear(); return ds_dict(d)


@app.delete("/api/datasets/{did}")
def archive_ds(did: int, u: User = Depends(need("upload")), db: Session = Depends(get_db)):
    d = own_dataset(db, u, did); db.query(Incident).filter_by(dataset_id=d.id, org_id=u.org_id).delete(); d.status = "archived"; d.n_imported = 0
    db.commit(); audit(db, u, "dataset_archive", d.name); _fc_cache.clear(); return {"ok": True}


# ---------------------------------------------------------------- ML
def mv_dict(m, full=True):
    t = (m.metrics or {}).get("test") or {}
    out = dict(id=m.id, run_id=m.run_id, algo=m.algo, name=m.name, version=m.version, status=m.status, dataset_id=m.dataset_id, created=m.created.isoformat(),
               is_champion=m.is_champion, recommended=m.recommended, error=m.error, accuracy=t.get("accuracy"), f1_macro=t.get("f1_macro"),
               val_f1_macro=((m.metrics or {}).get("val") or {}).get("f1_macro"))
    if full: out.update(metrics=m.metrics, params=m.params, features=m.features, artifact_path=os.path.basename(m.artifact_path or ""))
    return out


def run_training(org_id, dataset_id, user_id, run_id, ids):
    db = SessionLocal()
    try:
        df = inc_df(db, org_id)
        if dataset_id: df = df  # all org data; dataset id is recorded for provenance
        if df.empty: raise ValueError("No imported incidents. Import a dataset first.")
        shared, res = ml.train_all(df[["ts", "lat", "lon", "amount"]], os.path.join(DATA, "models"), run_id)
        best = max(res, key=lambda r: r["val"]["f1_macro"])
        for r in res:
            mv = db.get(ModelVersion, ids[r["algo"] if r["algo"] in ids else "xgboost"])
            mv.metrics = dict(val=r["val"], test=r["test"], importance=r["importance"], thresholds=shared["thresholds"], splits=shared["splits"],
                              label_distribution=shared["label_distribution"], test_geographic_coverage=shared["test_geographic_coverage"], n_cells=shared["n_cells"],
                              hotspots=shared["hotspots"], test_series=r["test"].get("series"))
            mv.params = r["params"]; mv.features = shared["features"]; mv.artifact_path = r["path"]; mv.status = "trained"; mv.name = r["name"]; mv.algo = r["algo"]
            mv.recommended = r is best
        db.commit(); notify(db, org_id, "model_training_completed", f"Training run {run_id} finished. Recommended: {best['name']} (validation macro-F1 {best['val']['f1_macro']:.3f}).")
    except Exception as e:
        db.rollback()
        for mid in ids.values():
            mv = db.get(ModelVersion, mid); mv.status = "failed"; mv.error = str(e)
        db.commit(); notify(db, org_id, "model_training_failed", str(e))
    finally:
        db.close()


@app.post("/api/ml/train")
def train(b: TrainIn, bg: BackgroundTasks, u: User = Depends(need("train")), db: Session = Depends(get_db)):
    if db.query(func.count(Incident.id)).filter_by(org_id=u.org_id).scalar() == 0: raise HTTPException(422, "Import a dataset first")
    run_id = (db.query(func.max(ModelVersion.run_id)).filter_by(org_id=u.org_id).scalar() or 0) + 1; ids = {}
    for algo, name in [("logreg", "Logistic Regression"), ("random_forest", "Random Forest"), ("xgboost", "XGBoost")]:
        v = db.query(func.count(ModelVersion.id)).filter_by(org_id=u.org_id, algo=algo).scalar() + 1
        mv = ModelVersion(org_id=u.org_id, run_id=run_id, algo=algo, name=name, version=v, status="training", dataset_id=b.dataset_id, trained_by=u.id)
        db.add(mv); db.flush(); ids[algo] = mv.id
    db.commit(); audit(db, u, "train_start", f"run {run_id}"); bg.add_task(run_training, u.org_id, b.dataset_id, u.id, run_id, ids)
    return {"run_id": run_id, "status": "training", "model_ids": ids}


@app.get("/api/ml/models")
def models(u: User = Depends(need("view")), db: Session = Depends(get_db)):
    return [mv_dict(m, False) for m in db.query(ModelVersion).filter_by(org_id=u.org_id).order_by(ModelVersion.id.desc())]


@app.get("/api/ml/training-history")
def history(u: User = Depends(need("view")), db: Session = Depends(get_db)):
    return models(u, db)


def own_model(db, u, mid):
    m = db.get(ModelVersion, mid)
    if not m or m.org_id != u.org_id: raise HTTPException(404, "Model not found")
    return m


@app.get("/api/ml/models/{mid}")
def model_detail(mid: int, u: User = Depends(need("view")), db: Session = Depends(get_db)): return mv_dict(own_model(db, u, mid))


@app.get("/api/ml/models/{mid}/metrics")
def model_metrics(mid: int, u: User = Depends(need("view")), db: Session = Depends(get_db)): return own_model(db, u, mid).metrics


@app.post("/api/ml/models/{mid}/publish")
def publish(mid: int, u: User = Depends(need("publish")), db: Session = Depends(get_db)):
    m = own_model(db, u, mid)
    if m.status != "trained": raise HTTPException(422, "Only trained models can be published")
    db.query(ModelVersion).filter_by(org_id=u.org_id, is_champion=True).update({"is_champion": False}); m.is_champion = True; db.commit()
    audit(db, u, "model_publish", f"{m.name} v{m.version}"); _fc_cache.clear(); return mv_dict(m, False)


@app.post("/api/ml/compare")
def compare(b: dict, u: User = Depends(need("view")), db: Session = Depends(get_db)):
    out = []
    for i in b.get("ids", []):
        m = own_model(db, u, i); t = (m.metrics or {}).get("test", {})
        out.append(dict(id=m.id, name=f"{m.name} v{m.version}", accuracy=t.get("accuracy"), precision_macro=t.get("precision_macro"), recall_macro=t.get("recall_macro"),
                        f1_macro=t.get("f1_macro"), roc_auc=t.get("roc_auc_ovr"), pr_auc=t.get("pr_auc_macro"), brier=t.get("brier"), topk=(t.get("topk") or {}).get("model_precision")))
    return out


@app.post("/api/ml/predict")
def predict(b: PredictIn, u: User = Depends(need("predict")), db: Session = Depends(get_db)):
    mv = champion(db, u.org_id, b.model_id)
    if not mv or mv.status != "trained": raise HTTPException(422, "No published model. An administrator must publish a trained model first.")
    if b.cell_id: cid = b.cell_id
    elif b.lat is not None and b.lon is not None:
        if not (-90 <= b.lat <= 90 and -180 <= b.lon <= 180): raise HTTPException(422, "Invalid coordinates")
        cid = str(ml.cell_ids([b.lat], [b.lon])[0])
    else: raise HTTPException(422, "Provide lat/lon or cell_id")
    try: wk = pd.Timestamp(b.date)
    except Exception: raise HTTPException(422, "Invalid date")
    art = artifact(mv); d = ml.prep(inc_df(db, u.org_id)[["ts", "lat", "lon", "amount"]])
    warnings = []
    if cid not in art["cells"]: warnings.append("This cell had no incidents in the training period; the model has no history for it, so confidence is low.")
    if wk.to_period("W").start_time > d.week.max() + pd.Timedelta(days=28):
        warnings.append("Target date is more than 4 weeks beyond the latest data; lag features are mostly zero and the estimate is unreliable.")
    r = ml.predict_cells(art, d, [cid], wk, with_explain=True)[0]
    r.update(model=f"{mv.name} v{mv.version}", model_version_id=mv.id, target_week=str(wk.to_period("W").start_time.date()), warnings=warnings,
             created=datetime.utcnow().isoformat(), disclaimer="Statistical risk estimate for human review; not evidence of criminal activity.")
    if b.save:
        p = Prediction(org_id=u.org_id, user_id=u.id, cell_id=cid, lat=r["lat"], lon=r["lon"], target_week=r["target_week"], risk=r["risk"], probabilities=r["probabilities"],
                       explanation=r["explanation"], model_version_id=mv.id, warnings=warnings)
        db.add(p); db.commit(); r["prediction_id"] = p.id; audit(db, u, "predict", f"{cid} {r['target_week']} -> {r['risk']}")
    return r


# ---------------------------------------------------------------- predictions
@app.get("/api/predictions")
def predictions(q: str = "", risk: str = "", u: User = Depends(need("view")), db: Session = Depends(get_db)):
    qq = db.query(Prediction).filter_by(org_id=u.org_id)
    if risk: qq = qq.filter_by(risk=risk)
    if q: qq = qq.filter(Prediction.cell_id.contains(q))
    return [dict(id=p.id, created=p.created.isoformat(), cell_id=p.cell_id, target_week=p.target_week, risk=p.risk, probability=max((p.probabilities or {"x": 0}).values()),
                 probabilities=p.probabilities, model_version_id=p.model_version_id, review_status=p.review_status) for p in qq.order_by(Prediction.id.desc()).limit(500)]


@app.patch("/api/predictions/{pid}")
def review_pred(pid: int, b: dict, u: User = Depends(need("case_edit")), db: Session = Depends(get_db)):
    p = db.get(Prediction, pid)
    if not p or p.org_id != u.org_id: raise HTTPException(404, "Not found")
    if b.get("review_status") not in ("Unreviewed", "Reviewed", "Dismissed"): raise HTTPException(422, "Invalid status")
    p.review_status = b["review_status"]; db.commit(); return {"ok": True}


def csv_response(df, name):
    s = io.StringIO(); df.to_csv(s, index=False)
    return StreamingResponse(iter([s.getvalue()]), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/api/predictions/export")
def export_pred(u: User = Depends(need("view")), db: Session = Depends(get_db)):
    return csv_response(pd.DataFrame(predictions("", "", u, db)).drop(columns=["probabilities"], errors="ignore"), "predictions.csv")


# ---------------------------------------------------------------- dashboard
def month_counts(d): return d.groupby(d.ts.dt.to_period("M").astype(str)).size()


@app.get("/api/dashboard/overview")
def overview(start: str = None, end: str = None, bank: str = None, u: User = Depends(need("view")), db: Session = Depends(get_db)):
    d = inc_df(db, u.org_id, start, end, bank); mv = champion(db, u.org_id)
    last_train = db.query(func.max(ModelVersion.created)).filter_by(org_id=u.org_id, status="trained").scalar()
    active = db.query(Dataset).filter_by(org_id=u.org_id, status="imported").order_by(Dataset.id.desc()).first()
    risk_dist, high_areas, fc_week = {}, 0, None
    if mv and not d.empty:
        fc, fc_week = forecast_all(db, u.org_id, mv)
        for r in fc: risk_dist[r["risk"]] = risk_dist.get(r["risk"], 0) + 1
        high_areas = risk_dist.get("High", 0)
    out = dict(kpi=dict(records=len(d), incidents=int(d.complaint_id.nunique()) if len(d) else 0, cells=int(d.cell_id.nunique()) if len(d) else 0, high_risk_areas=high_areas,
                        predictions=db.query(func.count(Prediction.id)).filter_by(org_id=u.org_id).scalar(), model_accuracy=((mv.metrics or {}).get("test") or {}).get("accuracy") if mv else None,
                        active_dataset=active.name if active else None, last_training=last_train.isoformat() if last_train else None,
                        champion=f"{mv.name} v{mv.version}" if mv else None),
               risk_distribution=risk_dist, forecast_week=fc_week,
               historical_vs_predicted=(mv.metrics or {}).get("test_series") if mv else None)
    if len(d):
        mc = month_counts(d); out["monthly"] = dict(labels=list(mc.index), values=[int(v) for v in mc.values])
        hc = d.groupby(d.ts.dt.hour).size().reindex(range(24), fill_value=0); out["hourly"] = [int(v) for v in hc.values]
        bins = [0, 5000, 10000, 20000, 40000, 80000, 1e12]; labs = ["<5k", "5-10k", "10-20k", "20-40k", "40-80k", "80k+"]
        ac = pd.cut(d.amount, bins, labels=labs).value_counts().reindex(labs, fill_value=0); out["amount_dist"] = dict(labels=labs, values=[int(v) for v in ac.values])
        bc = d.bank_id.value_counts(); out["banks"] = dict(labels=list(bc.index), values=[int(v) for v in bc.values])
        lc = d.location.value_counts().head(12); out["locations"] = dict(labels=list(lc.index), values=[int(v) for v in lc.values])
    return out


@app.get("/api/dashboard/trends")
def trends(u: User = Depends(need("view")), db: Session = Depends(get_db)):
    d = inc_df(db, u.org_id)
    if d.empty: return {"labels": [], "values": []}
    w = d.groupby(d.ts.dt.to_period("W").dt.start_time).size()
    return dict(labels=[str(i.date()) for i in w.index], values=[int(v) for v in w.values])


@app.get("/api/dashboard/geographic-summary")
def geo_summary(u: User = Depends(need("view")), db: Session = Depends(get_db)):
    d = inc_df(db, u.org_id)
    return [] if d.empty else [dict(region=k, count=int(v)) for k, v in d.location.str.split(" - ").str[0].value_counts().items()]


# ---------------------------------------------------------------- geo
@app.get("/api/geo/cells")
def geo_cells(start: str = None, end: str = None, bank: str = None, u: User = Depends(need("view")), db: Session = Depends(get_db)):
    d = inc_df(db, u.org_id, start, end, bank)
    if d.empty: return []
    g = d.groupby("cell_id").agg(count=("id", "size"), total_amount=("amount", "sum"), avg_amount=("amount", "mean"), region=("location", lambda s: s.str.split(" - ").str[0].mode().iat[0])).reset_index()
    out = []
    for r in g.itertuples():
        la, lo = ml.cell_center(r.cell_id)
        out.append(dict(cell_id=r.cell_id, lat=la, lon=lo, bounds=[[la - ml.CELL / 2, lo - ml.CELL / 2], [la + ml.CELL / 2, lo + ml.CELL / 2]], count=int(r.count),
                        total_amount=float(r.total_amount), avg_amount=float(r.avg_amount), region=r.region))
    return out


@app.get("/api/geo/risk-map")
def risk_map(week: str = None, model_id: int = None, u: User = Depends(need("view")), db: Session = Depends(get_db)):
    mv = champion(db, u.org_id, model_id)
    if not mv: return dict(cells=[], week=None, model=None)
    fc, wk = forecast_all(db, u.org_id, mv, week)
    for r in fc: r["bounds"] = [[r["lat"] - ml.CELL / 2, r["lon"] - ml.CELL / 2], [r["lat"] + ml.CELL / 2, r["lon"] + ml.CELL / 2]]
    return dict(cells=fc, week=wk, model=f"{mv.name} v{mv.version}")


@app.get("/api/geo/hotspots")
def hotspots(n: int = 10, u: User = Depends(need("view")), db: Session = Depends(get_db)):
    cells = geo_cells(None, None, None, u, db); hist = sorted(cells, key=lambda c: -c["count"])[:n]
    mv = champion(db, u.org_id); pred = []
    if mv:
        fc, wk = forecast_all(db, u.org_id, mv)
        pred = sorted(fc, key=lambda r: -r["probabilities"]["High"])[:n]
    return dict(historical=hist, predicted=pred)


@app.get("/api/geo/cell/{cid}")
def cell_detail(cid: str, u: User = Depends(need("view")), db: Session = Depends(get_db)):
    d = inc_df(db, u.org_id); d = d[d.cell_id == cid]
    if d.empty: raise HTTPException(404, "No historical incidents in this cell")
    la, lo = ml.cell_center(cid)
    out = dict(cell_id=cid, region=d.location.str.split(" - ").str[0].mode().iat[0], lat=la, lon=lo, incidents=int(len(d)),
               total_amount=float(d.amount.sum()), avg_amount=float(d.amount.mean()), median_amount=float(d.amount.median()), max_amount=float(d.amount.max()),
               first=str(d.ts.min().date()), last=str(d.ts.max().date()), top_banks=d.bank_id.value_counts().head(3).to_dict(),
               weekly=dict(zip([str(i.date()) for i in d.groupby(d.ts.dt.to_period("W").dt.start_time).size().index], [int(v) for v in d.groupby(d.ts.dt.to_period("W").dt.start_time).size().values]))
               , prediction=None)
    mv = champion(db, u.org_id)
    if mv:
        art = artifact(mv); dd = ml.prep(inc_df(db, u.org_id)[["ts", "lat", "lon", "amount"]])
        r = ml.predict_cells(art, dd, [cid], dd.week.max() + pd.Timedelta(days=7), with_explain=True)[0]
        r.update(model=f"{mv.name} v{mv.version}", updated=datetime.utcnow().isoformat(), target_week=str((dd.week.max() + pd.Timedelta(days=7)).date())); out["prediction"] = r
    return out


# ---------------------------------------------------------------- analytics
@app.get("/api/analytics/transactions")
def a_tx(start: str = None, end: str = None, bank: str = None, u: User = Depends(need("view")), db: Session = Depends(get_db)):
    d = inc_df(db, u.org_id, start, end, bank)
    if d.empty: return {}
    a = d.amount; z = (a - a.mean()) / (a.std() or 1)
    daily = d.groupby(d.ts.dt.date).size()
    wd = d.groupby(d.ts.dt.dayofweek).size().reindex(range(7), fill_value=0)
    anomalies = d[z > 3].sort_values("amount", ascending=False).head(15)
    bins = np.histogram(a, bins=12)
    return dict(stats=dict(count=len(d), mean=float(a.mean()), median=float(a.median()), std=float(a.std()), min=float(a.min()), max=float(a.max()), p95=float(a.quantile(.95)), total=float(a.sum())),
                histogram=dict(labels=[f"{int(bins[1][i])}-{int(bins[1][i + 1])}" for i in range(12)], values=[int(v) for v in bins[0]]),
                weekday=[int(v) for v in wd.values], hourly=[int(v) for v in d.groupby(d.ts.dt.hour).size().reindex(range(24), fill_value=0).values],
                daily=dict(labels=[str(k) for k in daily.index], values=[int(v) for v in daily.values]),
                anomalies=[dict(transaction_id=r.transaction_id, ts=str(r.ts), amount=r.amount, bank_id=r.bank_id, cell_id=r.cell_id, z=float(z[r.Index])) for r in anomalies.itertuples()])


@app.get("/api/analytics/transactions/export")
def a_tx_export(start: str = None, end: str = None, bank: str = None, u: User = Depends(need("view")), db: Session = Depends(get_db)):
    d = inc_df(db, u.org_id, start, end, bank)
    return csv_response(d[["transaction_id", "ts", "amount", "bank_id", "cell_id", "location", "incident_type"]], "transactions_anonymized.csv")  # no coordinates exported


@app.get("/api/analytics/banks")
def a_banks(u: User = Depends(need("view")), db: Session = Depends(get_db)):
    d = inc_df(db, u.org_id)
    if d.empty: return {}
    g = d.groupby("bank_id").agg(count=("id", "size"), total=("amount", "sum"), mean=("amount", "mean"), cells=("cell_id", "nunique")).reset_index().sort_values("count", ascending=False)
    piv = d.groupby([d.ts.dt.to_period("M").astype(str), "bank_id"]).size().unstack(fill_value=0)
    types = d.groupby(["bank_id", "incident_type"]).size().unstack(fill_value=0)
    h = d.groupby(["bank_id", d.ts.dt.year]).size().unstack(fill_value=0)
    return dict(summary=g.to_dict("records"), months=list(piv.index), trend={b: [int(v) for v in piv[b]] for b in piv.columns}, types=dict(banks=list(types.index), cols=list(types.columns), data=types.values.tolist()),
                yearly={str(c): {b: int(v) for b, v in h[c].items()} for c in h.columns})


@app.get("/api/analytics/incidents")
def a_inc(u: User = Depends(need("view")), db: Session = Depends(get_db)):
    d = inc_df(db, u.org_id)
    if d.empty: return {}
    t = d.groupby(["incident_type", d.ts.dt.to_period("Q").astype(str)]).size().unstack(fill_value=0)
    return dict(by_type=d.incident_type.value_counts().to_dict(), quarters=list(t.columns), by_type_quarter={k: [int(v) for v in t.loc[k]] for k in t.index},
                by_region=d.location.str.split(" - ").str[0].value_counts().to_dict())


# ---------------------------------------------------------------- cases
CASE_STATUS = ["New", "Under Review", "Reviewed", "Closed"]


@app.get("/api/cases")
def cases(u: User = Depends(need("view")), db: Session = Depends(get_db)):
    out = []
    for c in db.query(Case).filter_by(org_id=u.org_id).order_by(Case.id.desc()):
        notes = [dict(user=n.user_email, text=n.text, created=n.created.isoformat()) for n in db.query(CaseNote).filter_by(case_id=c.id)]
        out.append(dict(id=c.id, title=c.title, category=c.category, region=c.region, cell_id=c.cell_id, status=c.status, created=c.created.isoformat(), notes=notes))
    return out


@app.post("/api/cases")
def new_case(b: CaseIn, u: User = Depends(need("case_edit")), db: Session = Depends(get_db)):
    c = Case(org_id=u.org_id, title=b.title, category=b.category, region=b.region, cell_id=b.cell_id, created_by=u.id); db.add(c); db.commit(); audit(db, u, "case_create", b.title); return {"id": c.id}


def own_case(db, u, cid):
    c = db.get(Case, cid)
    if not c or c.org_id != u.org_id: raise HTTPException(404, "Case not found")
    return c


@app.patch("/api/cases/{cid}")
def case_status(cid: int, b: dict, u: User = Depends(need("case_edit")), db: Session = Depends(get_db)):
    c = own_case(db, u, cid)
    if b.get("status") not in CASE_STATUS: raise HTTPException(422, "Invalid status")
    c.status = b["status"]; db.commit(); audit(db, u, "case_status", f"{cid} -> {c.status}"); return {"ok": True}


@app.post("/api/cases/{cid}/notes")
def case_note(cid: int, b: NoteIn, u: User = Depends(need("case_edit")), db: Session = Depends(get_db)):
    own_case(db, u, cid); db.add(CaseNote(case_id=cid, user_email=u.email, text=b.text[:2000])); db.commit(); return {"ok": True}


# ---------------------------------------------------------------- reports
def build_report_data(db, u):
    d = inc_df(db, u.org_id); mv = champion(db, u.org_id); ds = db.query(Dataset).filter_by(org_id=u.org_id, status="imported").order_by(Dataset.id.desc()).first()
    rep = dict(generated=datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"), org=db.get(Organization, u.org_id).name, by=u.email, records=len(d), dataset=ds.name if ds else "none",
               synthetic=bool(ds and ds.synthetic), quality=(ds.quality if ds else {}), model=None, top_hist=[], top_pred=[], monthly=[])
    if len(d):
        rep["range"] = f"{d.ts.min().date()} to {d.ts.max().date()}"; mc = month_counts(d); rep["monthly"] = [(k, int(v)) for k, v in mc.items()]
        rep["top_hist"] = [(k, int(v)) for k, v in d.cell_id.value_counts().head(10).items()]
        rep["regions"] = [(k, int(v)) for k, v in d.location.str.split(" - ").str[0].value_counts().items()]
    if mv and len(d):
        t = mv.metrics["test"]; rep["model"] = dict(name=f"{mv.name} v{mv.version}", acc=t["accuracy"], f1=t["f1_macro"], roc=t["roc_auc_ovr"], pr=t["pr_auc_macro"], topk=t["topk"], thr=mv.metrics["thresholds"])
        fc, wk = forecast_all(db, u.org_id, mv); rep["forecast_week"] = wk
        rep["top_pred"] = [(r["cell_id"], r["risk"], round(r["probabilities"]["High"], 3)) for r in sorted(fc, key=lambda r: -r["probabilities"]["High"])[:10]]
        rep["importance"] = [(i["feature"], round(i["importance"], 3)) for i in mv.metrics["importance"][:8]]
    return rep


LIMITS = ["Predictions are statistical risk estimates for aggregate decision support and human review; they are NOT evidence of criminal activity.",
          "Risk classes are derived from historical incident counts per grid cell-week, not from verified criminal outcomes.",
          "Feature attributions describe model sensitivity, not causation.",
          "If the dataset is synthetic, evaluation metrics do not indicate real-world accuracy."]


@app.post("/api/reports/generate")
def gen_report(b: ReportIn, u: User = Depends(need("report")), db: Session = Depends(get_db)):
    if b.kind not in ("pdf", "xlsx"): raise HTTPException(422, "kind must be pdf or xlsx")
    r = build_report_data(db, u)
    if not r["records"]: raise HTTPException(422, "No data to report on")
    fn = f"report_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(3)}.{b.kind}"; path = os.path.join(DATA, "reports", fn)
    if b.kind == "xlsx":
        with pd.ExcelWriter(path) as w:
            pd.DataFrame([("Organization", r["org"]), ("Generated", r["generated"]), ("Dataset", r["dataset"]), ("Synthetic data", r["synthetic"]), ("Records", r["records"]),
                          ("Date range", r.get("range")), ("Model", (r["model"] or {}).get("name")), ("Forecast week", r.get("forecast_week"))], columns=["Item", "Value"]).to_excel(w, sheet_name="Summary", index=False)
            pd.DataFrame(r["monthly"], columns=["Month", "Incidents"]).to_excel(w, sheet_name="Monthly trend", index=False)
            pd.DataFrame(r["top_hist"], columns=["Cell", "Historical incidents"]).to_excel(w, sheet_name="Historical hotspots", index=False)
            pd.DataFrame(r["top_pred"], columns=["Cell", "Predicted risk", "P(High)"]).to_excel(w, sheet_name="Predicted risk", index=False)
            if r["model"]: pd.DataFrame(r["importance"], columns=["Feature", "Importance"]).to_excel(w, sheet_name="Feature importance", index=False)
            pd.DataFrame(LIMITS, columns=["Limitations"]).to_excel(w, sheet_name="Limitations", index=False)
    else:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib import colors
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
        st = getSampleStyleSheet(); el = [Paragraph("CYBERTRACE AI - Investigation Report", st["Title"]),
                                           Paragraph(f"{r['org']} | generated {r['generated']} by {r['by']}", st["Normal"]), Spacer(1, 10)]
        def tbl(rows, head):
            t = Table([head] + [list(map(str, x)) for x in rows]); t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f766e")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                                                                                       ("GRID", (0, 0), (-1, -1), .3, colors.grey), ("FONTSIZE", (0, 0), (-1, -1), 8)])); return t
        el += [Paragraph("1. Executive summary", st["Heading2"]), Paragraph(f"Dataset <b>{r['dataset']}</b> ({'SYNTHETIC' if r['synthetic'] else 'user-supplied'}) with {r['records']} records covering {r.get('range')}. "
              f"{'Champion model: ' + r['model']['name'] if r['model'] else 'No model has been published.'}", st["Normal"])]
        q = r["quality"] or {}
        el += [Paragraph("2. Dataset details", st["Heading2"]), tbl([("Total rows", q.get("total")), ("Valid", q.get("valid")), ("Invalid", q.get("invalid")), ("Duplicates", q.get("duplicates")), ("Outliers (IQR)", q.get("outliers_iqr"))], ["Metric", "Value"])]
        el += [Paragraph("3. Geographic analysis (by region)", st["Heading2"]), tbl(r.get("regions", []), ["Region", "Incidents"]), Paragraph("Top historical cells", st["Heading3"]), tbl(r["top_hist"], ["Cell", "Incidents"])]
        el += [Paragraph("4. Historical incident trend", st["Heading2"]), tbl(r["monthly"], ["Month", "Incidents"])]
        if r["model"]:
            m = r["model"]
            el += [Paragraph(f"5. Predicted geographic risk (week of {r.get('forecast_week')})", st["Heading2"]), tbl(r["top_pred"], ["Cell", "Risk", "P(High)"]),
                   Paragraph("6. Model information (held-out TEST period)", st["Heading2"]),
                   tbl([("Model", m["name"]), ("Accuracy", f"{m['acc']:.3f}"), ("Macro F1", f"{m['f1']:.3f}"), ("ROC-AUC (OvR)", m["roc"] and f"{m['roc']:.3f}"), ("PR-AUC", m["pr"] and f"{m['pr']:.3f}"),
                         ("Top-K precision (model)", f"{m['topk']['model_precision']:.3f}"), ("Top-K precision (persistence baseline)", f"{m['topk']['persistence_baseline_precision']:.3f}")], ["Metric", "Value"]),
                   Paragraph("7. Feature importance", st["Heading2"]), tbl(r["importance"], ["Feature", "Importance"])]
        el += [Paragraph("8. Limitations", st["Heading2"])] + [Paragraph("- " + l, st["Normal"]) for l in LIMITS]
        el += [Paragraph("9. Recommendations", st["Heading2"]), Paragraph("Use high-risk cells only to prioritise human review and resource planning. Do not act against individuals or accounts on the basis of this report.", st["Normal"])]
        SimpleDocTemplate(path, pagesize=A4).build(el)
    rp = Report(org_id=u.org_id, kind=b.kind, filename=fn, path=path, created_by=u.email); db.add(rp); db.commit()
    notify(db, u.org_id, "report_completed", f"Report {fn} ready"); audit(db, u, "report_generate", fn); return {"id": rp.id, "filename": fn}


@app.get("/api/reports")
def reports(u: User = Depends(need("view")), db: Session = Depends(get_db)):
    return [dict(id=r.id, kind=r.kind, filename=r.filename, created=r.created.isoformat(), by=r.created_by) for r in db.query(Report).filter_by(org_id=u.org_id).order_by(Report.id.desc())]


@app.get("/api/reports/{rid}/download")
def dl_report(rid: int, u: User = Depends(need("view")), db: Session = Depends(get_db)):
    r = db.get(Report, rid)
    if not r or r.org_id != u.org_id or not os.path.exists(r.path): raise HTTPException(404, "Report not found")
    return FileResponse(r.path, filename=r.filename)


# ---------------------------------------------------------------- admin
@app.get("/api/users")
def users(u: User = Depends(need("manage_users")), db: Session = Depends(get_db)):
    return [dict(id=x.id, email=x.email, name=x.name, role=x.role, active=x.active) for x in db.query(User).filter_by(org_id=u.org_id)]


class NewUser(BaseModel):
    name: str; email: str; password: str; role: str


@app.post("/api/users")
def add_user(b: NewUser, u: User = Depends(need("manage_users")), db: Session = Depends(get_db)):
    if b.role not in ROLES or b.role == "super_admin": raise HTTPException(422, "Invalid role")
    if len(b.password) < 8 or "@" not in b.email: raise HTTPException(422, "Valid email and 8+ char password required")
    if db.query(User).filter_by(email=b.email.lower()).first(): raise HTTPException(409, "Email exists")
    n = User(org_id=u.org_id, email=b.email.lower(), name=b.name, role=b.role, pw_hash=hash_pw(b.password)); db.add(n); db.commit(); audit(db, u, "user_create", f"{b.email} as {b.role}"); return {"id": n.id}


@app.patch("/api/users/{uid}")
def edit_user(uid: int, b: dict, u: User = Depends(need("manage_users")), db: Session = Depends(get_db)):
    t = db.get(User, uid)
    if not t or t.org_id != u.org_id: raise HTTPException(404, "User not found")
    if "role" in b:
        if b["role"] not in ROLES or b["role"] == "super_admin": raise HTTPException(422, "Invalid role")
        t.role = b["role"]
    if "active" in b: t.active = bool(b["active"])
    db.commit(); audit(db, u, "user_update", f"{t.email}: {b}"); return {"ok": True}


@app.get("/api/audit")
def audit_logs(u: User = Depends(need("audit")), db: Session = Depends(get_db)):
    return [dict(id=a.id, created=a.created.isoformat(), email=a.email, action=a.action, detail=a.detail) for a in db.query(AuditLog).filter_by(org_id=u.org_id).order_by(AuditLog.id.desc()).limit(300)]


@app.get("/api/notifications")
def notifications(u: User = Depends(need("view")), db: Session = Depends(get_db)):
    return [dict(id=n.id, kind=n.kind, message=n.message, created=n.created.isoformat()) for n in db.query(Notification).filter_by(org_id=u.org_id).order_by(Notification.id.desc()).limit(30)]


@app.get("/api/banks")
def bank_list(u: User = Depends(need("view")), db: Session = Depends(get_db)):
    return [r[0] for r in db.query(Incident.bank_id).filter_by(org_id=u.org_id).distinct().order_by(Incident.bank_id)]


app.mount("/", StaticFiles(directory=os.path.join(BASE, "frontend"), html=True), name="ui")
