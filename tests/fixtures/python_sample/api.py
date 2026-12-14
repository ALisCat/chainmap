from fastapi import Body, Depends, FastAPI, Header, Path, Query
from pydantic import BaseModel, Field

app = FastAPI()


def get_current_user(token: str = Header(None)) -> str:
    """校验 token 并返回用户名。"""
    return token or ""


def get_db():
    """数据库连接。"""
    return None


class CreateUserReq(BaseModel):
    """新建用户入参"""

    name: str = Field(..., max_length=20)
    age: int = 0
    tags: list[str] = []
    phone: str = Field(..., regex=r"^1\d{10}$")


class UserVO(BaseModel):
    id: int
    name: str


class UserEntity:
    id: int
    name: str
    phone: str


class UserService:
    repo: UserRepo

    def find(self, id: int) -> UserVO:
        entity = self.repo.select(id)
        return UserVO()

    def create(self, req: CreateUserReq) -> UserVO:
        self.repo.insert(req)
        return UserVO()


class UserRepo:
    def select(self, id: int) -> UserEntity:
        return UserEntity()

    def insert(self, req: CreateUserReq) -> int:
        return 0


@app.get(
    "/api/users/{user_id}",
    summary="查询用户详情",
    description="按用户 ID 查询，支持分页与关键字过滤",
    tags=["用户"],
)
async def find_user(
    user_id: int,
    page: int = 1,
    keyword: str = Query(None, description="姓名模糊搜索"),
    token: str = Header(None),
    db=Depends(get_db),
) -> UserVO:
    """查询用户详情

    按用户 ID 返回基础资料，不含敏感字段。
    """
    service = UserService()
    return service.find(user_id)


@app.post("/api/users", summary="新建用户", tags=["用户"])
async def create_user(
    req: CreateUserReq = Body(...),
    dry_run: bool = Query(False),
    user=Depends(get_current_user),
) -> UserVO:
    """新建用户

    手机号唯一性由 service 层校验。
    """
    service = UserService()
    return service.create(req)


@app.get("/api/users/{user_id}/avatar", include_in_schema=False)
async def get_avatar(user_id: int = Path(...), size: int = Query(64)) -> UserVO:
    service = UserService()
    return service.find(user_id)


@app.get("/api/legacy/users", deprecated=True)
async def legacy_list() -> UserVO:
    """已废弃的列表接口

    Deprecated: 请改用 GET /api/users
    """
    service = UserService()
    return service.find(0)
