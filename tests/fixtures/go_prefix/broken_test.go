package main

import (
	"net/http"

	"github.com/gin-gonic/gin"
)

// TestOnlyRoute 只存在于测试里的路由，绝不能被当成生产接口。
func TestOnlyRoute(c *gin.Context) {}

func TestHelperRegister(r *gin.Engine) {
	r.GET("/test-only", TestOnlyRoute)
	http.DefaultClient.CloseIdleConnections()
}
