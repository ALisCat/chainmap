package com.example.demo.service;

public interface UserService {
    UserVO findById(Long id);
    UserVO create(UserCreateDTO dto);
}
