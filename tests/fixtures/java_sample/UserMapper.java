package com.example.demo.mapper;

public interface UserMapper {
    UserEntity selectById(Long id);
    int insert(UserEntity entity);
}
