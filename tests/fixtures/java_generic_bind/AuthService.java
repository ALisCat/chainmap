package com.example.generic.auth;

import javax.servlet.http.HttpServletRequest;

/**
 * 泛型鉴权接口。真实项目（某开源后台项目）就是这种形状：
 * `interface AuthService<R>` + `class SimpleWebAuthServiceImpl implements
 * AuthService<HttpServletRequest>`。
 */
public interface AuthService<R> {

    String check(R request);
}
