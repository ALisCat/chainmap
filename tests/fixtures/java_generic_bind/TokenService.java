package com.example.generic.util;

/**
 * 位于 util 包、但确实是分层组件的类：名字以 `Service` 结尾。

 * 工具包排除不能一刀切——`common.mybatis.util.MultiLanguageService` 这种
 * 就摆在 util 包里，砍掉它会漏掉真实的业务下游。所以只有"util 包 + 没有
 * 分层强后缀"才排除。
 */
public class TokenService {

    public String issue(String user) {
        return "token-" + user;
    }
}
