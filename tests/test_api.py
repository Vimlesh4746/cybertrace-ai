import os, sys, tempfile
tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = f"sqlite:///{tmp}/test.db"; os.environ["RATE_LIMIT"] = "100000"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
import numpy as np, pandas as pd, pytest
from fastapi.testclient import TestClient
from app.main import app
from app import ml, datagen

c = TestClient(app)
DEMO = os.path.join(os.path.dirname(__file__), "..", "data", "demo_synthetic_dataset.csv")


def reg(org, email):
    r = c.post("/api/auth/register", json={"name": "T", "email": email, "password": "Password123", "organization": org}); assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


@pytest.fixture(scope="module")
def A():
    h = reg("OrgA", "a@test.io")
    ds = c.post("/api/datasets/load-demo", headers=h).json(); assert ds["status"] == "validated"
    assert c.post(f"/api/datasets/{ds['id']}/import", headers=h).status_code == 200
    r = c.post("/api/ml/train", json={"dataset_id": ds["id"]}, headers=h); assert r.status_code == 200
    ms = c.get("/api/ml/models", headers=h).json(); assert len(ms) == 3 and all(m["status"] == "trained" for m in ms)
    c.post(f"/api/ml/models/{[m for m in ms if m['recommended']][0]['id']}/publish", headers=h)
    return h


def test_auth_and_validation():
    assert c.post("/api/auth/login", json={"email": "no@x.io", "password": "bad"}).status_code == 401
    assert c.get("/api/auth/me").status_code == 401
    assert c.post("/api/auth/register", json={"name": "x", "email": "bad", "password": "short", "organization": "Z"}).status_code == 422
    h = reg("OrgAuth", "auth@test.io"); assert c.get("/api/auth/me", headers=h).json()["role"] == "org_admin"
    c.post("/api/auth/logout", headers=h); assert c.get("/api/auth/me", headers=h).status_code == 401


def test_rbac(A):
    c.post("/api/users", json={"name": "v", "email": "v@test.io", "password": "Password123", "role": "viewer"}, headers=A)
    t = c.post("/api/auth/login", json={"email": "v@test.io", "password": "Password123"}).json()["token"]; V = {"Authorization": f"Bearer {t}"}
    assert c.get("/api/dashboard/overview", headers=V).status_code == 200
    assert c.post("/api/ml/train", json={}, headers=V).status_code == 403
    assert c.post("/api/ml/predict", json={"lat": 28.6, "lon": 77.2, "date": "2026-01-05"}, headers=V).status_code == 403
    assert c.get("/api/users", headers=V).status_code == 403 and c.get("/api/audit", headers=V).status_code == 403


def test_org_isolation(A):
    B = reg("OrgB", "b@test.io")
    assert c.get("/api/datasets", headers=B).json() == []
    assert c.get("/api/dashboard/overview", headers=B).json()["kpi"]["records"] == 0
    mid = c.get("/api/ml/models", headers=A).json()[0]["id"]
    assert c.get(f"/api/ml/models/{mid}", headers=B).status_code == 404
    did = c.get("/api/datasets", headers=A).json()[0]["id"]; assert c.get(f"/api/datasets/{did}", headers=B).status_code == 404
    assert c.post("/api/ml/predict", json={"lat": 28.6, "lon": 77.2, "date": "2026-01-05"}, headers=B).status_code in (403, 422)


def test_upload_security_and_quality():
    h = reg("OrgUp", "up@test.io")
    assert c.post("/api/datasets/upload", files={"file": ("x.exe", b"abc")}, headers=h).status_code == 415
    r = c.post("/api/datasets/upload", files={"file": ("bad.csv", b"a,b\n1,2\n")}, headers=h).json()
    assert r["status"] == "validation_failed" and r["quality"]["errors"]
    assert c.post(f"/api/datasets/{r['id']}/import", headers=h).status_code == 422
    r = c.post("/api/datasets/upload", files={"file": ("d.csv", open(DEMO, "rb").read())}, headers=h).json()
    q = r["quality"]; assert q["duplicates"] > 0 and q["invalid"] > 0 and q["valid"] + q["invalid"] + q["duplicates"] >= q["total"] - 20


def test_prediction_and_dashboard(A):
    cell = c.get("/api/geo/hotspots", headers=A).json()["historical"][0]["cell_id"]
    r = c.post("/api/ml/predict", json={"cell_id": cell, "date": "2026-01-05"}, headers=A).json()
    p = r["probabilities"]; assert abs(sum(p.values()) - 1) < 1e-6 and r["risk"] == max(p, key=p.get) and r["explanation"]
    assert c.post("/api/ml/predict", json={"lat": 999, "lon": 0, "date": "2026-01-05"}, headers=A).status_code == 422
    assert len(c.get("/api/predictions", headers=A).json()) >= 1
    o = c.get("/api/dashboard/overview", headers=A).json(); assert o["kpi"]["records"] == c.get("/api/analytics/transactions", headers=A).json()["stats"]["count"]
    assert c.get("/api/geo/risk-map", headers=A).json()["cells"]
    for k in ("pdf", "xlsx"):
        rid = c.post("/api/reports/generate", json={"kind": k}, headers=A).json()["id"]; assert c.get(f"/api/reports/{rid}/download", headers=A).status_code == 200


def test_ml_no_leakage_and_chronology():
    df = datagen.generate(n=3000).drop_duplicates("transaction_id"); df = df[(df.latitude < 90) & (df.transaction_amount > 0)]
    df = df.rename(columns={"transaction_timestamp": "ts", "latitude": "lat", "longitude": "lon", "transaction_amount": "amount"})[["ts", "lat", "lon", "amount"]]
    d = ml.prep(df); cells = list(d.cell.unique()[:5]); weeks = pd.date_range(d.week.min(), d.week.max(), freq="7D")
    p1 = ml.build_panel(d, cells, weeks, []); cut = weeks[40]
    d2 = d[d.week < cut]; p2 = ml.build_panel(d2, cells, weeks, [])  # remove all data from cut onwards
    a = p1[p1.week == cut].set_index("cell")[ml.FEATURES].sort_index(); b = p2[p2.week == cut].set_index("cell")[ml.FEATURES].sort_index()
    assert np.allclose(a.values, b.values), "features for week t must not depend on data from t onwards"
    sh, res = ml.train_all(df, tempfile.mkdtemp(), 1); s = sh["splits"]
    assert s["train"][1] < s["validation"][0] and s["validation"][1] < s["test"][0]
    for r in res:
        art = ml.load(r["path"]); P = ml.proba_full(art["model"], np.zeros((2, len(ml.FEATURES))) + 1)
        assert np.allclose(P.sum(1), 1) and (P >= 0).all()
    sh2, res2 = ml.train_all(df, tempfile.mkdtemp(), 2); assert abs(res[1]["test"]["f1_macro"] - res2[1]["test"]["f1_macro"]) < 1e-9
