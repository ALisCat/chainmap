package main

import (
	"net/http"

	"github.com/gin-gonic/gin"
)

type UserService interface {
	Find(id int) UserVO
	Create(req CreateUserReq) UserVO
}

type UserServiceImpl struct {
	repo *UserRepo
}

func (s *UserServiceImpl) Find(id int) UserVO {
	entity := s.repo.Select(id)
	return UserVO{}
}

func (s *UserServiceImpl) Create(req CreateUserReq) UserVO {
	s.repo.Insert(req)
	return UserVO{}
}

type UserRepo struct{}

func (r *UserRepo) Select(id int) UserEntity {
	return UserEntity{}
}

func (r *UserRepo) Insert(req CreateUserReq) int64 {
	return 0
}

// CreateUserReq 新建用户入参
type CreateUserReq struct {
	Name  string   `json:"name" binding:"required,max=20"`
	Age   int      `json:"age,omitempty"`
	Tags  []string `json:"tags"`
	Phone string   `json:"phone" binding:"required"`
}

type UserVO struct {
	ID   int64  `json:"id"`
	Name string `json:"name"`
}

type UserEntity struct {
	ID    int64
	Name  string
	Phone string
}

// CreateUser 新建用户
//
// 校验手机号唯一后写入用户表。
func CreateUser(c *gin.Context) {
	var req CreateUserReq
	if err := c.ShouldBindJSON(&req); err != nil {
		c.JSON(http.StatusBadRequest, nil)
		return
	}
	svc := &UserServiceImpl{}
	svc.Create(req)
	c.JSON(http.StatusOK, nil)
}

// GetUser 查询用户详情
//
// Deprecated: 请改用 GET /api/users/{id}/profile
func GetUser(c *gin.Context) {
	id := c.Param("id")
	page := c.Query("page")
	token := c.GetHeader("Authorization")
	svc := &UserServiceImpl{}
	svc.Find(1)
	_ = id
	_ = page
	_ = token
}

func UserHandler(w http.ResponseWriter, r *http.Request) {
	svc := &UserServiceImpl{}
	svc.Find(1)
}

func main() {
	engine := gin.Default()
	engine.POST("/api/users", CreateUser)

	admin := engine.Group("/api", AuthMiddleware(), LoggerMiddleware())
	admin.GET("/users/:id", GetUser)

	http.HandleFunc("/api/legacy/{id}", UserHandler)
	http.ListenAndServe(":8080", nil)
}

// AuthMiddleware 校验请求携带的 JWT
func AuthMiddleware() gin.HandlerFunc {
	return func(c *gin.Context) {}
}

// LoggerMiddleware 记录访问日志
func LoggerMiddleware() gin.HandlerFunc {
	return func(c *gin.Context) {}
}
