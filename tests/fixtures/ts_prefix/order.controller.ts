import { Controller, Get, Param, Post, Body } from '@nestjs/common';

export class CreateOrderDto {
  note: string;
}

@Controller('orders')
export class OrderController {
  @Get(':id')
  findOne(@Param('id') id: string): Promise<{}> {
    return null;
  }

  @Post()
  create(@Body() dto: CreateOrderDto): Promise<{}> {
    return null;
  }
}
