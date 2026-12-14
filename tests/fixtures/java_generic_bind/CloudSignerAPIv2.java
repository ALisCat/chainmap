package com.example.generic.util;

/**
 * 厂商 SDK 形状的工具类：名字里带 `APIv2`。

 * `COMPONENT_NAME` 是按大小写不敏感匹配的（Go 的包名需要它），于是 "APIv2"
 * 会命中 `Api`。这类工具类进链路只会把真实依赖挤到后面，必须靠"util 包 +
 * 没有分层强后缀"排除掉。
 */
public class CloudSignerAPIv2 {

    public String sign(String payload) {
        return payload + ".sig";
    }
}
