export * from './lib/api-config';
export * from './lib/api-error';
export * from './lib/cart-store';
export * from './lib/idempotency-key';
export * from './lib/interceptors';
export * from './lib/order-status';
export * from './lib/permissions';
export * from './lib/product-details';
export * from './lib/products';
export * from './lib/purchases';
export * from './lib/search';
export * from './lib/store';

// Los clientes y los tipos salen de las APIs con `npm run api:generate`.
export * from './lib/generated/audit/models';
export { AuditClient } from './lib/generated/audit/services';
export * from './lib/generated/orders/models';
export { OrdersClient } from './lib/generated/orders/services';
// El único tipo con el mismo nombre en las dos APIs, y con la misma forma.
export type { ErrorResponse } from './lib/generated/orders/models';
