package com.example.generic.web;

import com.example.generic.auth.AuthService;
import com.example.generic.util.CloudSignerAPIv2;
import com.example.generic.util.TokenService;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import javax.servlet.http.HttpServletRequest;

/**
 * 字段类型和接口实现都带泛型实参——两条都要剥掉 `<...>`，链路才走得通。
 */
@RestController
@RequestMapping("/auth")
public class AuthController {

    @Autowired
    private AuthService<HttpServletRequest> authService;

    @Autowired
    private CloudSignerAPIv2 signer;

    @Autowired
    private TokenService tokenService;

    @PostMapping("/check")
    public String check(HttpServletRequest request) {
        String signed = signer.sign("probe");
        return tokenService.issue(authService.check(request)) + signed;
    }
}
