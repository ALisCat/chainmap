package com.example.demo.web;

import org.springframework.web.bind.annotation.*;

/**
 * 空行分隔 Javadoc 的样本
 */
@RestController
@RequestMapping("/gap")
public class JavadocGapController {

    /**
     * 通过id查询诊断字典表
     *
     * @param id id
     * @return R
     */
    
    @Operation(summary = "通过id查询", description = "通过id查询")
    @GetMapping("/{id}")
    public String getById(@PathVariable("id") Long id) {
        return null;
    }

    /**
     * 隔多行空行的接口
     *
     */
    
    
    @GetMapping("/multi")
    public String multi() {
        return null;
    }

    /*
     * 普通块注释不是 Javadoc
     */
    
    @GetMapping("/plain")
    public String plain() {
        return null;
    }

    /**
     * 字段注释不应被下面的方法认领
     */
    private String field;

    @GetMapping("/after-field")
    public String afterField() {
        return null;
    }
}
