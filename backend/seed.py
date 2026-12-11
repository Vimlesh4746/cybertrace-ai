"""Create demo org/users, import the SYNTHETIC dataset, train 3 models and publish the recommended one."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fastapi.testclient import TestClient
from app.main import app, hash_pw
from app.db import SessionLocal, DATA
from app.models import Organization, User
from app import datagen

DEMO = [("admin@cybertrace.local", "Admin@12345", "org_admin", "Demo Administrator"),
        ("scientist@cybertrace.local", "Scientist@12345", "data_scientist", "Demo Data Scientist"),
        ("analyst@cybertrace.local", "Analyst@12345", "analyst", "Demo Analyst"),
        ("viewer@cybertrace.local", "Viewer@12345", "viewer", "Demo Viewer")]


def main():
    db = SessionLocal()
    if db.query(User).filter_by(email=DEMO[0][0]).first():
        print("Demo data already seeded."); return
    org = Organization(name="Demo Organization (synthetic data)"); db.add(org); db.flush()
    for e, p, r, n in DEMO: db.add(User(org_id=org.id, email=e, name=n, role=r, pw_hash=hash_pw(p)))
    db.commit(); db.close()
    csv = os.path.join(DATA, "demo_synthetic_dataset.csv")
    if not os.path.exists(csv): datagen.generate().to_csv(csv, index=False)
    c = TestClient(app)
    tok = c.post("/api/auth/login", json={"email": DEMO[0][0], "password": DEMO[0][1]}).json()["token"]; H = {"Authorization": f"Bearer {tok}"}
    ds = c.post("/api/datasets/load-demo", headers=H).json(); print("Validated:", ds["quality"]["valid"], "valid rows of", ds["quality"]["total"])
    c.post(f"/api/datasets/{ds['id']}/import", headers=H); print("Imported. Training 3 models (about 30-60 s)...")
    c.post("/api/ml/train", json={"dataset_id": ds["id"]}, headers=H)
    ms = c.get("/api/ml/models", headers=H).json()
    for m in ms: print(f"  {m['name']:<22} {m['status']}  test acc={m['accuracy']}  macroF1={m['f1_macro']}  recommended={m['recommended']}")
    rec = next((m for m in ms if m["recommended"]), None)
    if rec: c.post(f"/api/ml/models/{rec['id']}/publish", headers=H); print("Published:", rec["name"])
    # sample prediction + report so history/reports are populated
    c.post("/api/ml/predict", json={"cell_id": c.get("/api/geo/hotspots", headers=H).json()["historical"][0]["cell_id"], "date": "2026-01-05"}, headers=H)
    c.post("/api/reports/generate", json={"kind": "pdf"}, headers=H); c.post("/api/reports/generate", json={"kind": "xlsx"}, headers=H)
    print("Seed complete.")


if __name__ == "__main__":
    main()
