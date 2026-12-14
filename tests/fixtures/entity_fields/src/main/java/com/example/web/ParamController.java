package com.example.web;

import com.example.entity.UserReq;
import io.swagger.v3.oas.annotations.Parameter;
import org.springframework.web.bind.annotation.CookieValue;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import javax.validation.Valid;

/**
 * 参数来源样本：覆盖 body / query / path / header / cookie 与 unknown。
 */
@RestController
@RequestMapping("/param")
public class ParamController {

    /** 多种来源混在一个方法里 */
    @PostMapping("/save")
    public String save(@RequestBody @Valid UserReq req,
                       @RequestParam(value = "page", required = false) int page,
                       @RequestParam(defaultValue = "10") int size,
                       String keyword,
                       @RequestHeader("X-Token") String token,
                       @CookieValue(value = "sid", required = false) String sid,
                       @Parameter(description = "页码说明") @RequestParam int pn) {
        return "ok";
    }

    /** 复杂类型无注解：Spring 的绑定方式取决于 Content-Type，静态扫描只能给 unknown */
    @GetMapping("/query/{id}")
    public String query(UserReq filter, @PathVariable Long id) {
        return "ok";
    }
}
