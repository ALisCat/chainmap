from fastapi import APIRouter

from ..deps import CurrentUser, DbDep

router = APIRouter(prefix="/orders")


@router.get("/{order_id}")
def read_order(order_id: int) -> dict:
    """订单详情"""
    return {}


@router.post("")
def create_order(user: CurrentUser, db: DbDep) -> dict:
    """新建订单"""
    return {}
