package com.example.web;

import com.example.base.BaseEntity;

/**
 * 歧义继承样本：WebVo 所在包没有自己的 BaseEntity，而 com.example.base 与
 * com.example.entity 各有一个，无法消歧，extends_refs 应留空而不是随便挑一个。
 */
public class WebVo extends BaseEntity {

    private String webName;
}
