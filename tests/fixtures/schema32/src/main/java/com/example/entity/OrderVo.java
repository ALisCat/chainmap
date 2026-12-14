package com.example.entity;

/**
 * 同包继承样本：OrderVo 所在包下有一个自己的 BaseEntity，
 * 应解析为 com.example.entity.BaseEntity，而不是 com.example.base 那个。
 */
public class OrderVo extends BaseEntity {

    private Long orderId;
}
