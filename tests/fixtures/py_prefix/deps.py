from typing import Annotated

from fastapi import Depends


def get_current_user() -> dict:
    return {}


# 鉴权依赖的别名：真实项目普遍这么写，路由函数签名里只有 CurrentUser
CurrentUser = Annotated[dict, Depends(get_current_user)]


def get_db() -> object:
    return object()


# 普通依赖，不是鉴权
DbDep = Annotated[object, Depends(get_db)]
