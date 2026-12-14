import { Body, Controller, Get, Param, Post, Query, UseGuards } from '@nestjs/common';
import { ApiExcludeEndpoint, ApiOperation, ApiTags } from '@nestjs/swagger';
import { IsString, MaxLength } from 'class-validator';

export class CreateUserDto {
  @IsString()
  @MaxLength(20)
  name: string;

  age?: number;

  @IsString()
  phone: string;
}

export class UserVO {
  id: number;
  name: string;
}

export interface UserService {
  find(id: number): UserVO;
  create(dto: CreateUserDto): UserVO;
}

export class JwtAuthGuard {}

@ApiTags('用户')
@Controller('/api/users')
export class UserController {
  constructor(private userService: UserService) {}

  /**
   * 查询用户详情
   *
   * 按用户 ID 返回基础资料。
   */
  @ApiOperation({ summary: '查询用户详情', description: '按用户 ID 返回基础资料' })
  @UseGuards(JwtAuthGuard)
  @Get('/:id')
  async findUser(@Param('id') id: number, @Query('detail') detail?: boolean): Promise<UserVO> {
    return this.userService.find(id);
  }

  @ApiOperation({ summary: '新建用户' })
  @Post('/')
  async createUser(@Body() dto: CreateUserDto): Promise<UserVO> {
    return this.userService.create(dto);
  }

  /**
   * 内部调试接口
   *
   * @deprecated 调试专用，不对外暴露
   */
  @ApiExcludeEndpoint()
  @Get('/debug')
  async debug(): Promise<UserVO> {
    return this.userService.find(0);
  }
}
