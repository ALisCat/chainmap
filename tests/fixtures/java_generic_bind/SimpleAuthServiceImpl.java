package com.example.generic.auth;

import javax.servlet.http.HttpServletRequest;

/**
 * 实现类：implements 带泛型实参，抽取时必须剥掉 `<...>` 才能绑回 AuthService。
 */
public class SimpleAuthServiceImpl implements AuthService<HttpServletRequest> {

    @Override
    public String check(HttpServletRequest request) {
        String token = request.getHeader("Authorization");
        return token == null ? "" : token.trim();
    }
}
