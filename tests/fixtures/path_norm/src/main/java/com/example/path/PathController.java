package com.example.path;

import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * 路径规范化样本，覆盖三种真实写法。
 */
@RestController
@RequestMapping("admin/count")
public class PathController {

    /** 类级路径缺前导斜杠 -> 应补成 /admin/count/list */
    @GetMapping("/list")
    public String list() {
        return "ok";
    }

    /** 方法注解无参 -> 不应产出 /admin/count/ 这种尾斜杠 */
    @PostMapping
    public String save() {
        return "ok";
    }

    /** 方法级显式根路径 -> 保留尾斜杠，源码本意就是 /admin/count/ */
    @DeleteMapping(value = "/")
    public String remove() {
        return "ok";
    }
}
