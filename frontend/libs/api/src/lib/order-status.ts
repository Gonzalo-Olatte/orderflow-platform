import type { OrderStatus } from './generated/orders/models';

/** Órdenes que todavía esperan algo del cliente, de la tienda o del courier. */
export const ACTIVE_ORDERS: readonly OrderStatus[] = [
  'PENDING_PAYMENT',
  'AWAITING_DISPATCH',
  'IN_DISPATCH',
  'DELIVERY_FAILED',
  'RETURN_PENDING',
];

/** Órdenes terminadas. Una entregada puede volver a estar activa si el cliente pide el retracto. */
export const PAST_ORDERS: readonly OrderStatus[] = ['DELIVERED', 'RETURNED', 'CANCELLED'];
