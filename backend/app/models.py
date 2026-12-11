from datetime import datetime
from sqlalchemy import Column, Integer, String, Float, DateTime, Boolean, ForeignKey, Text, JSON, Index
from .db import Base


class Organization(Base):
    __tablename__ = "organizations"
    id = Column(Integer, primary_key=True); name = Column(String, unique=True); created = Column(DateTime, default=datetime.utcnow)


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True); org_id = Column(Integer, ForeignKey("organizations.id"), index=True)
    email = Column(String, unique=True, index=True); name = Column(String); role = Column(String, default="viewer")
    pw_hash = Column(String); active = Column(Boolean, default=True); created = Column(DateTime, default=datetime.utcnow)


class Dataset(Base):
    __tablename__ = "datasets"
    id = Column(Integer, primary_key=True); org_id = Column(Integer, ForeignKey("organizations.id"), index=True)
    name = Column(String); filename = Column(String); path = Column(String); status = Column(String, default="uploaded")
    quality = Column(JSON); mapping = Column(JSON); n_imported = Column(Integer, default=0); synthetic = Column(Boolean, default=False)
    created = Column(DateTime, default=datetime.utcnow); created_by = Column(Integer)


class Incident(Base):
    __tablename__ = "incidents"
    id = Column(Integer, primary_key=True); org_id = Column(Integer, index=True); dataset_id = Column(Integer, index=True)
    transaction_id = Column(String); complaint_id = Column(String); ts = Column(DateTime, index=True)
    amount = Column(Float); bank_id = Column(String, index=True); location = Column(String)
    lat = Column(Float); lon = Column(Float); cell_id = Column(String, index=True)
    incident_type = Column(String); withdrawal_status = Column(String)
    __table_args__ = (Index("ix_inc_org_ts", "org_id", "ts"),)


class ModelVersion(Base):
    __tablename__ = "model_versions"
    id = Column(Integer, primary_key=True); org_id = Column(Integer, index=True); run_id = Column(Integer, index=True)
    algo = Column(String); name = Column(String); version = Column(Integer); status = Column(String, default="training")
    dataset_id = Column(Integer); created = Column(DateTime, default=datetime.utcnow); metrics = Column(JSON); params = Column(JSON)
    features = Column(JSON); artifact_path = Column(String); error = Column(Text); is_champion = Column(Boolean, default=False)
    recommended = Column(Boolean, default=False); trained_by = Column(Integer)


class Prediction(Base):
    __tablename__ = "predictions"
    id = Column(Integer, primary_key=True); org_id = Column(Integer, index=True); user_id = Column(Integer)
    cell_id = Column(String, index=True); lat = Column(Float); lon = Column(Float); target_week = Column(String)
    risk = Column(String); probabilities = Column(JSON); explanation = Column(JSON); model_version_id = Column(Integer)
    created = Column(DateTime, default=datetime.utcnow); review_status = Column(String, default="Unreviewed"); warnings = Column(JSON)


class AuditLog(Base):
    __tablename__ = "activity_logs"
    id = Column(Integer, primary_key=True); org_id = Column(Integer, index=True); user_id = Column(Integer); email = Column(String)
    action = Column(String); detail = Column(Text); created = Column(DateTime, default=datetime.utcnow)


class Notification(Base):
    __tablename__ = "notifications"
    id = Column(Integer, primary_key=True); org_id = Column(Integer, index=True); kind = Column(String); message = Column(Text)
    created = Column(DateTime, default=datetime.utcnow); read = Column(Boolean, default=False)


class Case(Base):
    __tablename__ = "investigation_cases"
    id = Column(Integer, primary_key=True); org_id = Column(Integer, index=True); title = Column(String); category = Column(String)
    region = Column(String); cell_id = Column(String); status = Column(String, default="New"); created = Column(DateTime, default=datetime.utcnow); created_by = Column(Integer)


class CaseNote(Base):
    __tablename__ = "investigation_notes"
    id = Column(Integer, primary_key=True); case_id = Column(Integer, ForeignKey("investigation_cases.id")); user_email = Column(String)
    text = Column(Text); created = Column(DateTime, default=datetime.utcnow)


class Report(Base):
    __tablename__ = "generated_reports"
    id = Column(Integer, primary_key=True); org_id = Column(Integer, index=True); kind = Column(String); filename = Column(String)
    path = Column(String); created = Column(DateTime, default=datetime.utcnow); created_by = Column(String)
