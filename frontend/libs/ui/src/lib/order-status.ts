import type { OrderOut, OrderStatus, Store } from '@orderflow/api';
import type { Tone } from './badge';
import type { IconName } from './icon';

/** Cómo se muestra un estado (docs/ui-spec.md §5.5). */
export interface StatusView {
  readonly label: string;
  readonly tone: Tone;
  readonly icon: IconName;
  /** Paso del avance, desde 0; -1 si la orden salió del camino normal. */
  readonly step: number;
}

/** Con el tipo de la API: si suma un estado, esto no compila hasta decidir cómo se muestra. */
export const STATUSES: Readonly<Record<OrderStatus, StatusView>> = {
  PENDING_PAYMENT: { label: 'Pendiente de pago', tone: 'warn', icon: 'clock', step: 0 },
  AWAITING_DISPATCH: { label: 'Pagada, por despachar', tone: 'info', icon: 'card', step: 1 },
  IN_DISPATCH: { label: 'En despacho', tone: 'info', icon: 'truck', step: 2 },
  DELIVERED: { label: 'Entregada', tone: 'ok', icon: 'check', step: 3 },
  DELIVERY_FAILED: { label: 'No entregada', tone: 'bad', icon: 'alert', step: -1 },
  RETURN_PENDING: { label: 'Devolución en camino', tone: 'info', icon: 'back', step: -1 },
  RETURNED: { label: 'Devuelta', tone: 'neutral', icon: 'back', step: -1 },
  CANCELLED: { label: 'Cancelada', tone: 'bad', icon: 'cross', step: -1 },
};
const CONFIRMING: StatusView = { label: 'Confirmando pago', tone: 'info', icon: 'clock', step: 0 };

export function statusView(order: OrderOut): StatusView {
  return order.payment_in_progress ? CONFIRMING : STATUSES[order.status as OrderStatus];
}

/**
 * El aviso al recibir la orden de una compra. Si se reintentó mucho después, la orden ya creada puede
 * estar pagada o cancelada.
 */
export function createdNotice(order: OrderOut, store: Store): string {
  const view = statusView(order);
  return view === STATUSES.PENDING_PAYMENT
    ? `Orden creada. Págala antes ${store.deadline(order.pay_until)}`
    : `La orden ya estaba creada: ${view.label}`;
}

/** Por qué se canceló una orden o falló su entrega, con el código de la API. */
export const ORDER_REASONS: Readonly<Record<string, string>> = {
  PAYMENT_REJECTED: 'Pago rechazado',
  PAYMENT_EXPIRED: 'No se pagó a tiempo',
  CUSTOMER: 'Cancelada por el cliente',
  STORE: 'Cancelada por la tienda',
  LOST: 'El courier perdió el paquete',
  REFUSED: 'El cliente lo rechazó',
  UNREACHABLE: 'No se encontró al cliente',
};

/** "1 unidad volvió al stock", "3 unidades volvieron al stock". */
export function backInStock(units: number): string {
  return units === 1 ? '1 unidad volvió al stock' : `${String(units)} unidades volvieron al stock`;
}
