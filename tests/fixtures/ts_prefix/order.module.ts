import { MiddlewareConsumer, Module, NestModule, RequestMethod } from '@nestjs/common';
import { AuthMiddleware } from './auth.middleware';
import { OrderController } from './order.controller';

@Module({
  controllers: [OrderController],
})
export class OrderModule implements NestModule {
  configure(consumer: MiddlewareConsumer) {
    // 只保护写入，读取是公开的
    consumer
      .apply(AuthMiddleware)
      .forRoutes({ path: 'orders', method: RequestMethod.POST });
  }
}
