package handlers

import "github.com/gin-gonic/gin"

// @Summary 分页查询用户
// @Description 按页码返回用户列表
// @Description 只返回启用状态的记录
// @Tags user,admin
// @Produce json
// @Param page query int false "页码" default(1) minimum(1)
// @Param id path int true "按编号精确查询"
// @Success 200 {object} Response
// @Router /users [get]
func ListUsers(c *gin.Context) {
	page := c.DefaultQuery("page", "1")
	// 实现读的是查询串，声明写的是 path —— 冲突时以声明为准，下游该看到契约
	id := c.Query("id")
	c.JSON(200, gin.H{"page": page, "id": id})
}

// @Summary 新建用户
// @Tags user
// @Param name formData string true "姓名" enums(张三,李四)
// @Param age formData int false "年龄"
func CreateUser(c *gin.Context) {
	name := c.PostForm("name")
	age := c.PostForm("age")
	c.JSON(200, gin.H{"name": name, "age": age})
}

// @Summary 旧连通性探测
// @Deprecated
func LegacyPing(c *gin.Context) {
	c.JSON(200, gin.H{"ok": true})
}

// Health 健康检查
//
// 没有 swaggo 注解时退回 Go 的注释惯例：首词与函数名相同时剥掉。
func Health(c *gin.Context) {
	c.JSON(200, gin.H{"ok": true})
}
