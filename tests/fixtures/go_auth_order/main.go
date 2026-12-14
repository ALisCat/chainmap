package main

import "github.com/gin-gonic/gin"

func PublicHandler(c *gin.Context) {}

func PrivateHandler(c *gin.Context) {}

func AuthMiddleware(auto401 bool) gin.HandlerFunc {
	return func(c *gin.Context) {}
}

func main() {
	r := gin.Default()
	api := r.Group("/api")

	// 注册接口写在 Use 之前，此时 api 上还没有任何中间件
	api.POST("/users", PublicHandler)

	api.Use(AuthMiddleware(true))

	// 这一条才受中间件保护
	api.GET("/me", PrivateHandler)

	r.Run(":8080")
}
