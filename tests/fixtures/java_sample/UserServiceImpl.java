package com.example.demo.service.impl;

import org.springframework.stereotype.Service;

@Service
public class UserServiceImpl implements UserService {

    private final UserMapper userMapper;

    public UserServiceImpl(UserMapper userMapper) {
        this.userMapper = userMapper;
    }

    public UserVO findById(Long id) {
        UserEntity entity = userMapper.selectById(id);
        return convert(entity);
    }

    public UserVO create(UserCreateDTO dto) {
        UserEntity entity = toEntity(dto);
        userMapper.insert(entity);
        return convert(entity);
    }

    private UserVO convert(UserEntity entity) { return new UserVO(); }
    private UserEntity toEntity(UserCreateDTO dto) { return new UserEntity(); }
}
