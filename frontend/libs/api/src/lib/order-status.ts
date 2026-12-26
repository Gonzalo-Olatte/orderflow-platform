import type { OrderOut } from './generated/orders/models';

export type StatusTone = 'ok' | 'warn' | 'bad' | 'info' | 'neutral';

export interface StatusView {
  readonly label: string;
  readonly tone: StatusTone;
  /** Paso del avance, desde 0; -1 si salió del camino normal. */
  readonly step: number;
}

const NEUTRAL: StatusView = { label: 'Devuelta', tone: 'neutral', step: -1 };
const VIEWS: Readonly<Record<string, StatusView>> = {
  PENDING_PAYMENT: { label: 'Pendiente de pago', tone: 'warn', step: 0 },
  AWAITING_DISPATCH: { label: 'Pagada, por despachar', tone: 'info', step: 1 },
  IN_DISPATCH: { label: 'En despacho', tone: 'info', step: 2 },
  DELIVERED: { label: 'Entregada', tone: 'ok', step: 3 },
  DELIVERY_FAILED: { label: 'No entregada', tone: 'bad', step: -1 },
  RETURN_PENDING: { label: 'Devolución en camino', tone: 'info', step: -1 },
  RETURNED: NEUTRAL,
  CANCELLED: { label: 'Cancelada', tone: 'bad', step: -1 },
};

/** Cómo se muestra el estado de una orden (docs/ui-spec.md §5.5). */
export function statusView(order: OrderOut): StatusView {
  return VIEWS[order.status] ?? { ...NEUTRAL, label: order.status };
}

export const REASONS: Readonly<Record<string, string>> = {
  PAYMENT_REJECTED: 'Pago rechazado',
  PAYMENT_EXPIRED: 'No se pagó a tiempo',
  CUSTOMER: 'Cancelada por el cliente',
  STORE: 'Cancelada por la tienda',
  LOST: 'El courier perdió el paquete',
  REFUSED: 'El cliente lo rechazó',
  UNREACHABLE: 'No se encontró al cliente',
};
