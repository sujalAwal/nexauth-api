from typing import List, Optional
from sqlalchemy import select, and_
from sqlalchemy.ext.asyncio import AsyncSession
from app.modules.chatbot.models.chitchat_pattern import ChitchatPattern


class ChitchatPatternRepository:
    """Repository for chitchat pattern persistence."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_active_patterns(self) -> List[ChitchatPattern]:
        result = await self.db.execute(
            select(ChitchatPattern)
            .where(ChitchatPattern.is_active == True)
            .where(ChitchatPattern.deleted_at.is_(None))
        )
        return list(result.scalars().all())

    async def get_patterns_by_type(self, pattern_type: str) -> List[ChitchatPattern]:
        result = await self.db.execute(
            select(ChitchatPattern)
            .where(ChitchatPattern.pattern_type == pattern_type)
            .where(ChitchatPattern.is_active == True)
            .where(ChitchatPattern.deleted_at.is_(None))
        )
        return list(result.scalars().all())

    async def add_pattern(
        self,
        pattern_type: str,
        pattern_text: str,
        is_regex: bool = False,
    ) -> ChitchatPattern:
        pattern = ChitchatPattern(
            pattern_type=pattern_type,
            pattern_text=pattern_text,
            is_regex=is_regex,
            is_active=True,
        )
        self.db.add(pattern)
        await self.db.flush()
        return pattern

    async def remove_pattern(self, pattern_id: str) -> bool:
        result = await self.db.execute(
            select(ChitchatPattern).where(ChitchatPattern.id == pattern_id)
        )
        pattern = result.scalar_one_or_none()
        if pattern:
            pattern.soft_delete()
            await self.db.flush()
            return True
        return False

    async def toggle_pattern(self, pattern_id: str) -> Optional[ChitchatPattern]:
        result = await self.db.execute(
            select(ChitchatPattern).where(ChitchatPattern.id == pattern_id)
        )
        pattern = result.scalar_one_or_none()
        if pattern:
            pattern.is_active = not pattern.is_active
            await self.db.flush()
            return pattern
        return None