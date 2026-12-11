import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, declarative_base

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA = os.path.join(BASE, "data")
for sub in ("", "uploads", "models", "reports"):
    os.makedirs(os.path.join(DATA, sub), exist_ok=True)
engine = create_engine(os.getenv("DATABASE_URL", f"sqlite:///{DATA}/cybertrace.db"), connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, autoflush=False)
Base = declarative_base()
