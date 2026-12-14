from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, func

from app.db.base import Base


class ConsentEvent(Base):
    __tablename__ = "privacy_consents"
    __table_args__ = (Index("ix_consent_subject_scope", "user_id", "scope", "id"),)

    id = Column(Integer, primary_key=True)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    scope = Column(String(32), nullable=False)
    granted = Column(Boolean, nullable=False)
    policy_version = Column(String(20), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AccessEvent(Base):
    __tablename__ = "privacy_access_events"
    __table_args__ = (Index("ix_access_subject_time", "elder_user_id", "created_at"),)

    id = Column(Integer, primary_key=True)
    elder_user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    guardian_user_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"))
    resource = Column(String(80), nullable=False)
    allowed = Column(Boolean, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
