import { OrderOut, OrderStatus, Permission, Permissions, Store } from '@orderflow/api';
import { IconName, Tone } from '@orderflow/ui';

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

/** Los estados del camino normal, en orden. */
export const STEPS = Object.values(STATUSES).filter(({ step }) => step >= 0);

export function statusView(order: OrderOut): StatusView {
  return order.payment_in_progress ? CONFIRMING : STATUSES[order.status as OrderStatus];
}

/** Los primeros 8 caracteres, para leerlo de un vistazo. */
export function shortNumber(order: OrderOut): string {
  return order.order_id.slice(0, 8);
}

const REASONS: Readonly<Record<string, string>> = {
  PAYMENT_REJECTED: 'Pago rechazado',
  PAYMENT_EXPIRED: 'No se pagó a tiempo',
  CUSTOMER: 'Cancelada por el cliente',
  STORE: 'Cancelada por la tienda',
  LOST: 'El courier perdió el paquete',
  REFUSED: 'El cliente lo rechazó',
  UNREACHABLE: 'No se encontró al cliente',
};

export function unitsOf(order: OrderOut): number {
  return order.lines.reduce((sum, { quantity }) => sum + quantity, 0);
}

/** "1 unidad volvió al stock", "3 unidades volvieron al stock". */
export function backInStock(units: number): string {
  return units === 1 ? '1 unidad volvió al stock' : `${String(units)} unidades volvieron al stock`;
}

/** El plazo, el seguimiento o el motivo, según el estado (docs/ui-spec.md §5.3). */
export function noteOf(order: OrderOut, store: Store): string {
  const reason = REASONS[order.cancel_reason ?? order.delivery_failure_reason ?? ''] ?? '';
  switch (order.status as OrderStatus) {
    case 'PENDING_PAYMENT':
      return order.payment_in_progress
        ? 'Esperando la respuesta de la pasarela'
        : `Pagar antes ${deadline(order.pay_until, store)}`;
    case 'AWAITING_DISPATCH':
      return 'Lista para preparar';
    case 'IN_DISPATCH':
      return `${String(order.courier)} · ${String(order.tracking_number)}`;
    case 'DELIVERED':
      return canRetract(order)
        ? `Retracto hasta el ${lastRetractDay(order, store)}, 23:59`
        : `El retracto venció el ${lastRetractDay(order, store)}`;
    case 'DELIVERY_FAILED':
      return order.delivery_failure_reason === 'LOST'
        ? `${reason}: reembolso solicitado`
        : `${reason}: vuelve a la bodega`;
    case 'RETURN_PENDING':
      return 'Retracto: falta recibir el producto';
    case 'RETURNED':
      return `${reason || 'Por retracto'}: reembolso solicitado`;
    case 'CANCELLED':
      return `${reason}: ${backInStock(unitsOf(order))}`;
  }
}

/** "de las 18:40", o "del 16-12-2026, 00:10" si no es hoy. */
export function deadline(instant: string, store: Store): string {
  const [day, time] = [store.date(instant), store.time(instant)];
  return day === store.date(new Date().toISOString()) ? `de las ${time}` : `del ${day}, ${time}`;
}

/** El plazo termina en la medianoche que cierra el último día: se muestra ese día, no el siguiente. */
export function lastRetractDay(order: OrderOut, store: Store): string {
  return store.date(new Date(retractEnd(order) - 1).toISOString());
}

function canRetract(order: OrderOut): boolean {
  return Date.now() < retractEnd(order);
}

function retractEnd(order: OrderOut): number {
  return Date.parse(String(order.retract_until));
}

export type Action =
  'pay' | 'cancel' | 'dispatch' | 'deliver' | 'fail' | 'lost' | 'receive' | 'retract';

/** Cada botón con los permisos que lo muestran: basta uno. */
export const ACTIONS: Readonly<Record<Action, { label: string; any: readonly Permission[] }>> = {
  pay: { label: 'Pagar', any: ['orders:pay_own'] },
  cancel: { label: 'Cancelar', any: ['orders:cancel', 'orders:cancel_own'] },
  dispatch: { label: 'Despachar', any: ['orders:dispatch'] },
  deliver: { label: 'Marcar entregada', any: ['orders:deliver'] },
  fail: { label: 'Registrar entrega fallida', any: ['orders:fail_delivery'] },
  lost: { label: 'Registrar pérdida', any: ['orders:fail_delivery'] },
  receive: { label: 'Recibir devolución', any: ['orders:receive_return'] },
  retract: { label: 'Retracto', any: ['orders:retract_own'] },
};

/** Lo que se puede hacer con la orden, y además permite la persona. */
export function actionsFor(
  order: OrderOut,
  secondsLeft: number | null,
  permissions: Permissions,
): readonly Action[] {
  return validActions(order, secondsLeft).filter((action) =>
    ACTIONS[action].any.some((permission) => permissions.can(permission)),
  );
}

function validActions(order: OrderOut, secondsLeft: number | null): readonly Action[] {
  switch (order.status as OrderStatus) {
    case 'PENDING_PAYMENT':
      if (order.payment_in_progress) return [];
      return (secondsLeft ?? 0) > 0 ? ['pay', 'cancel'] : ['cancel'];
    case 'AWAITING_DISPATCH':
      return ['dispatch', 'cancel'];
    case 'IN_DISPATCH':
      return ['deliver', 'fail'];
    case 'DELIVERY_FAILED':
      return order.delivery_failure_reason === 'LOST' ? ['receive'] : ['receive', 'lost'];
    case 'DELIVERED':
      return canRetract(order) ? ['retract'] : [];
    case 'RETURN_PENDING':
      return ['receive'];
    case 'RETURNED':
    case 'CANCELLED':
      return [];
  }
}

/** "12:34", o "1 h 42 min" si falta una hora o más. */
export function remaining(seconds: number): string {
  const minutes = Math.floor(seconds / 60);
  return minutes >= 60
    ? `${String(Math.floor(minutes / 60))} h ${String(minutes % 60)} min`
    : `${String(minutes)}:${String(seconds % 60).padStart(2, '0')}`;
}
