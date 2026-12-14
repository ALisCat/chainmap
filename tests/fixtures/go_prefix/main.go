package main

import "github.com/gin-gonic/gin"

// ListOrders 订单列表
//
// 挂在调用方给的前缀下，函数体里只有相对路径。
func ListOrders(router *gin.RouterGroup) {
	router.GET("/orders", handleListOrder)
	router.POST("/orders", handleCreateOrder)
}

func handleListOrder(c *gin.Context) {}

func handleCreateOrder(c *gin.Context) {}

func main() {
	r := gin.Default()
	api := r.Group("/api")
	v1 := api.Group("/v1")
	// 三层前缀叠在一起，注册函数只看到最后一层
	ListOrders(v1.Group("/shop"))
	r.Run(":8080")
}
