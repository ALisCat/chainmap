package com.example.entity;

import java.util.List;

/**
 * 入参实体样本：字段含基础类型、泛型、校验注解。
 */
public class UserReq {

    private String userName;

    @javax.validation.constraints.NotNull
    private String phone;

    private Integer age;

    private List<String> tags;

    public String getUserName() {
        return userName;
    }
}
