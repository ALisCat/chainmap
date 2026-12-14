package com.example.demo.web;

import org.springframework.web.bind.annotation.*;

/**
 * 语义字段样本控制器
 */
@RestController
@RequestMapping("/semantic")
@Tag(name = "用户管理", description = "用户的增删改查")
public class SemanticController {

    /**
     * 查询单个用户
     * 按编号精确匹配
     * @param id 用户编号
     */
    @GetMapping("/{id}")
    @Operation(summary = "查询用户", description = "按 ID 查询用户详情")
    @PreAuthorize("hasRole('ADMIN')")
    public UserVO find(@PathVariable Long id) {
        return null;
    }

    @PostMapping("/legacy")
    @Operation(summary = "旧接口", hidden = true)
    @Secured("ROLE_DOCTOR")
    @Deprecated
    public UserVO legacy() {
        return null;
    }

    /**
     * 仅靠注释提供标题的接口
     */
    @GetMapping("/doc-only")
    public UserVO docOnly() {
        return null;
    }
}
