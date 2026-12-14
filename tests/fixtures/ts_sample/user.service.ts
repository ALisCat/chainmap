import { Injectable } from '@nestjs/common';

export interface UserService {
  find(id: number): UserVO;
  create(dto: CreateUserDto): UserVO;
}

@Injectable()
export class UserServiceImpl implements UserService {
  constructor(private userRepo: UserRepo) {}

  find(id: number): UserVO {
    const entity = this.userRepo.select(id);
    return new UserVO();
  }

  create(dto: CreateUserDto): UserVO {
    this.userRepo.insert(dto);
    return new UserVO();
  }
}

export class UserRepo {
  select(id: number): UserEntity {
    return new UserEntity();
  }

  insert(dto: CreateUserDto): number {
    return 0;
  }
}

export class UserEntity {
  id: number;
  name: string;
  phone: string;
}

export class UserVO {
  id: number;
  name: string;
}
