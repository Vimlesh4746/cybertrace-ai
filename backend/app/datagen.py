"""Synthetic demonstration dataset generator.

*** EVERYTHING GENERATED HERE IS SYNTHETIC. ***  Regions are fictional, banks are anonymised IDs.
Incident intensity per sub-hotspot follows a mean-reverting random process (bursts that persist for a few
weeks), a mild yearly seasonality and region trends. There is NO ground-truth "risk label" in the file;
risk classes are derived later in ml.py from weekly incident counts per grid cell (documented there).
Metrics computed on this data say nothing about real-world accuracy.
"""
import numpy as np
import pandas as pd

REGIONS = [  # name, lat, lon, weight, trend
    ("Riverbend", 28.62, 77.20, 1.4, 0.5), ("Stonebridge", 28.95, 77.65, 1.0, -0.3),
    ("Maple Heights", 29.40, 76.95, 0.8, 0.0), ("Harbor Point", 29.00, 76.40, 1.1, 0.8),
    ("Greenfield", 28.30, 76.80, 0.9, 0.0), ("Oakridge", 29.70, 77.40, 0.7, 0.2),
    ("Silver Lake", 28.10, 77.60, 0.6, -0.5), ("Cedar Park", 29.25, 77.05, 1.2, 0.3),
]
TYPES = ["ATM cash-out", "UPI mule withdrawal", "Card cloning cash-out", "Phishing proceeds withdrawal"]


def generate(n=7200, seed=42, start="2024-01-01", end="2025-12-28"):
    rng = np.random.default_rng(seed)
    weeks = pd.date_range(start, end, freq="7D")
    W = len(weeks)
    hot = []  # sub-hotspots
    for name, lat, lon, w, tr in REGIONS:
        for k in range(3):
            hot.append(dict(region=name, sector=k + 1, lat=lat + rng.normal(0, .12), lon=lon + rng.normal(0, .12),
                            w=w * rng.uniform(.5, 1.5), tr=tr))
    I = np.zeros((len(hot), W))
    for s, h in enumerate(hot):
        x = 0.0
        for t in range(W):
            x = 0.8 * x + rng.normal(0, .55)
            I[s, t] = h["w"] * (1 + h["tr"] * (t / W - .5)) * (1 + .25 * np.sin(2 * np.pi * t / 52)) * np.exp(x)
    I = np.clip(I, 0, None)
    I *= n / I.sum()
    counts = rng.poisson(I)
    hour_w = np.array([5, 5, 4, 3, 2, 1, 1, 2, 3, 4, 5, 6, 6, 6, 5, 5, 5, 5, 6, 7, 8, 9, 8, 7], float)
    hour_w /= hour_w.sum()
    day_w = np.array([1, 1, 1, 1, 1.2, 1.5, 1.4]); day_w /= day_w.sum()
    banks = [f"BANK_{i:02d}" for i in range(1, 9)]
    bank_w = rng.dirichlet(np.ones(8) * 3)
    rows = []
    for s, h in enumerate(hot):
        for t in range(W):
            for _ in range(counts[s, t]):
                ts = weeks[t] + pd.Timedelta(days=int(rng.choice(7, p=day_w)), hours=int(rng.choice(24, p=hour_w)),
                                             minutes=int(rng.integers(0, 60)))
                if ts > pd.Timestamp(end) + pd.Timedelta(days=1):
                    continue
                rows.append(dict(
                    transaction_timestamp=ts, transaction_amount=round(float(np.clip(rng.lognormal(np.log(15000), .9), 500, 200000)), 2),
                    bank_id=str(rng.choice(banks, p=bank_w)), location=f"{h['region']} - Sector {h['sector']}",
                    latitude=round(h["lat"] + rng.normal(0, .02), 5), longitude=round(h["lon"] + rng.normal(0, .02), 5),
                    incident_type=str(rng.choice(TYPES, p=[.4, .3, .15, .15])), withdrawal_status="Verified"))
    df = pd.DataFrame(rows).sort_values("transaction_timestamp").reset_index(drop=True)
    df.insert(0, "transaction_id", [f"TXN-{i + 1:06d}" for i in range(len(df))])
    df.insert(1, "complaint_id", [f"CMP-{i // 2 + 1:06d}" for i in range(len(df))])
    # realistic dirt so the data-quality report is meaningful
    k = max(1, int(len(df) * .015)); dup = df.sample(k, random_state=1); df = pd.concat([df, dup], ignore_index=True)
    df.loc[df.sample(frac=.005, random_state=2).index, "bank_id"] = None
    df.loc[df.sample(n=10, random_state=3).index, "latitude"] = 999.0
    df.loc[df.sample(n=5, random_state=4).index, "transaction_amount"] = -1.0
    return df


if __name__ == "__main__":
    import os
    out = os.path.join(os.path.dirname(__file__), "..", "..", "data", "demo_synthetic_dataset.csv")
    d = generate(); d.to_csv(out, index=False); print(len(d), "rows ->", os.path.abspath(out))
