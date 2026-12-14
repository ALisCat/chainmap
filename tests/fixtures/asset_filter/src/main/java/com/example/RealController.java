package com.example;

import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class RealController {

    @GetMapping("/real")
    public String real() {
        return "ok";
    }
}
