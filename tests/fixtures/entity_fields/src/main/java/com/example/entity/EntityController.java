package com.example.entity;

import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * 同包引用样本：UserReq 有两个同名类，但本类与其中一个同包，应解析到同包那个。
 */
@RestController
@RequestMapping("/entity")
public class EntityController {

    @GetMapping("/byPath/{id}")
    public UserVO find(@PathVariable Long id, UserReq filter) {
        return null;
    }
}
