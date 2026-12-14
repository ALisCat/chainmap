from fastapi import APIRouter

from .routes import orders

api_router = APIRouter()
api_router.include_router(orders.router, prefix="/shop", tags=["shop"])
