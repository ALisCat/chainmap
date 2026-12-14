package com.example.path;

import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * 占位符前缀样本：前缀由配置决定，不能补前导斜杠。
 */
@RestController
@RequestMapping("${oss.http.prefix:}/oss")
public class PlaceholderEndpoint {

    @GetMapping("/bucket")
    public String buckets() {
        return "ok";
    }
}
