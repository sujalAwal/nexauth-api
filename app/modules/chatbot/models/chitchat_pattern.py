import uuid
from sqlalchemy import Column, String, Boolean, DateTime, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from app.database import Base
from app.utils.models.mixin.soft_delete import SoftDeleteMixin


class ChitchatPattern(Base, SoftDeleteMixin):
    __tablename__ = "chitchat_patterns"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    pattern_type = Column(String(50), nullable=False, index=True)
    pattern_text = Column(String(500), nullable=False)
    is_regex = Column(Boolean, default=False, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, onupdate=func.now())

    def __repr__(self) -> str:
        return f"<ChitchatPattern(id={self.id}, type={self.pattern_type}, text={self.pattern_text!r}, is_regex={self.is_regex})>"