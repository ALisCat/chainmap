package com.example.audit.controller;

import org.springframework.web.bind.annotation.*;

/**
 * 审计接口（类级注解收集样例）
 */
@RestController
@RequestMapping("/api/v1/audit")
@Inner(value = false)
@Tag(name = "审计")
public class AuditController {

    @GetMapping("/ping")
    public String ping() {
        return "pong";
    }

    @Inner
    @PostMapping("/submit")
    public String submit(@RequestBody String body) {
        return body;
    }
}
