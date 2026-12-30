import { OrderOut, OrderStatus, Permission, Permissions, Store } from '@orderflow/api';
import { backInStock, ORDER_REASONS, STATUSES } from '@orderflow/ui';

/** Los estados del camino normal, en orden. */
export const STEPS = Object.values(STATUSES).filter(({ step }) => step >= 0);

/** Los primeros 8 caracteres, para leerlo de un vistazo. */
export function shortNumber(order: OrderOut): string {
  return order.order_id.slice(0, 8);
}

export function unitsOf(order: OrderOut): number {
  return order.lines.reduce((sum, { quantity }) => sum + quantity, 0);
}

/** El plazo, el seguimiento o el motivo, según el estado (docs/ui-spec.md §5.3). */
export function noteOf(order: OrderOut, store: Store): string {
  const reason = ORDER_REASONS[order.cancel_reason ?? order.delivery_failure_reason ?? ''] ?? '';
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

export function lastRetractDay(order: OrderOut, store: Store): string {
  return store.lastDay(String(order.retract_until));
}

function canRetract(order: OrderOut): boolean {
  return Date.now() < Date.parse(String(order.retract_until));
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
