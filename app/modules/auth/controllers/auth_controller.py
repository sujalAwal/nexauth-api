from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from uuid import UUID
from app.database import get_db
from app.modules.auth.schemas.requests.auth_request import LoginRequest
from app.modules.users.models.users import User , TenantUser

auth_router = APIRouter()

@auth_router.post("/login")
async def login(
    req: LoginRequest,
    db: AsyncSession = Depends(get_db)
):
    if req.type == "others":
        # Query example
        result = await db.execute(select(User).where(User.email == req.email))
        user = result.scalar_one_or_none()
        
        if not user:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
        
        return {"message": "working", "user_id": user.id}

