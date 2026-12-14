package main

import (
	"github.com/gin-gonic/gin"

	"example.com/swagfixture/handlers"
)

func main() {
	r := gin.Default()
	v1 := r.Group("/api/v1")
	// 处理器在另一个包：语义必须能跨文件取到，否则标题全空
	v1.GET("/users", handlers.ListUsers)
	v1.POST("/users", handlers.CreateUser)
	v1.GET("/ping", handlers.LegacyPing)
	v1.GET("/health", handlers.Health)
}
