import { Products, Store, TimelineEvent } from '@orderflow/api';
import { backInStock, IconName, ORDER_REASONS, Tone } from '@orderflow/ui';

interface Line {
  readonly sku: string;
  readonly quantity: number;
}

/** Los campos que usan las frases; cada evento trae solo los suyos (`needs`). */
interface Payload {
  readonly lines: readonly Line[];
  readonly released: readonly Line[];
  readonly returned: readonly Line[];
  readonly total: string;
  readonly amount: string;
  readonly currency: string;
  readonly payment_ref: string;
  readonly courier: string;
  readonly tracking_number: string;
  readonly retract_until: string;
  readonly reason: string;
}

interface EventKind {
  readonly label: string;
  readonly icon: IconName;
  readonly tone: Tone;
  readonly needs: readonly (keyof Payload)[];
  readonly say: (payload: Payload, store: Store, products: Products) => string;
}

const KINDS: Readonly<Record<string, EventKind>> = {
  OrderCreated: {
    label: 'Orden creada',
    icon: 'orders',
    tone: 'warn',
    needs: ['lines', 'total', 'currency'],
    say: ({ lines, total, currency }, store, products) =>
      `Unidades apartadas: ${list(lines, products)}. Total: ${store.money(total, currency)}.`,
  },
  OrderPaid: {
    label: 'Pago aprobado',
    icon: 'card',
    tone: 'info',
    needs: ['total', 'currency', 'payment_ref'],
    say: ({ total, currency, payment_ref }, store) =>
      `La pasarela confirmó ${store.money(total, currency)}. Pago ${payment_ref}.`,
  },
  OrderDispatched: {
    label: 'Despachada',
    icon: 'truck',
    tone: 'info',
    needs: ['courier', 'tracking_number'],
    say: ({ courier, tracking_number }) =>
      `Salió de la bodega con ${courier}, seguimiento ${tracking_number}.`,
  },
  OrderDelivered: {
    label: 'Entregada',
    icon: 'check',
    tone: 'ok',
    needs: ['retract_until'],
    say: ({ retract_until }, store) =>
      `El cliente puede retractarse hasta el ${store.lastDay(retract_until)}, 23:59.`,
  },
  OrderRetracted: {
    label: 'Retracto aceptado',
    icon: 'back',
    tone: 'info',
    needs: [],
    say: () => 'El cliente debe devolver el producto.',
  },
  OrderDeliveryFailed: {
    label: 'No se pudo entregar',
    icon: 'alert',
    tone: 'bad',
    needs: ['reason'],
    say: ({ reason }) => `${reasonOf(reason)}.`,
  },
  OrderReturned: {
    label: 'Devolución recibida',
    icon: 'back',
    tone: 'neutral',
    needs: ['returned'],
    say: ({ returned }, _, products) => `${stockBack(returned, products)}.`,
  },
  OrderCancelled: {
    label: 'Cancelada',
    icon: 'cross',
    tone: 'bad',
    needs: ['reason', 'released'],
    say: ({ reason, released }, _, products) =>
      `${reasonOf(reason)}. ${stockBack(released, products)}.`,
  },
  RefundRequested: {
    label: 'Reembolso solicitado',
    icon: 'card',
    tone: 'warn',
    needs: ['amount', 'currency', 'reason'],
    say: ({ amount, currency, reason }, store) =>
      `Hay que devolver ${store.money(amount, currency)}. Motivo: ${refundReason(reason)}.`,
  },
};

const REFUNDS: Readonly<Record<string, string>> = {
  RETRACT: 'Retracto',
  DELIVERY_FAILED: 'No se pudo entregar',
};

/** Un evento como lo lee el operador. El evento técnico se muestra debajo, sin interpretar. */
export interface EventView {
  readonly label: string;
  readonly icon: IconName;
  readonly tone: Tone;
  /** Vacía si el evento es de un tipo desconocido o no trae los datos: queda su detalle. */
  readonly sentence: string;
}

export function eventView(event: TimelineEvent, store: Store, products: Products): EventView {
  const kind = KINDS[event.event_type];
  if (!kind) return { label: event.event_type, icon: 'clock', tone: 'neutral', sentence: '' };
  const payload = event.payload as Partial<Payload>;
  const complete = kind.needs.every((field) => payload[field] !== undefined);
  return { ...kind, sentence: complete ? kind.say(payload as Payload, store, products) : '' };
}

/** "3 min", "2 h 5 min" o "4 d 1 h"; vacío si no llega a un segundo. */
export function elapsed(from: TimelineEvent, to: TimelineEvent): string {
  const milliseconds = Date.parse(to.occurred_at) - Date.parse(from.occurred_at);
  const seconds = Math.floor(milliseconds / 1_000);
  const minutes = Math.floor(seconds / 60);
  const hours = Math.floor(minutes / 60);
  const days = Math.floor(hours / 24);
  if (days > 0) return `${String(days)} d ${String(hours % 24)} h`;
  if (hours > 0) return `${String(hours)} h ${String(minutes % 60)} min`;
  if (minutes > 0) return `${String(minutes)} min`;
  return seconds > 0 ? `${String(seconds)} s` : '';
}

function list(lines: readonly Line[], products: Products): string {
  return lines.map(({ sku, quantity }) => `${String(quantity)} × ${products.name(sku)}`).join(', ');
}

function stockBack(lines: readonly Line[], products: Products): string {
  const units = lines.reduce((sum, { quantity }) => sum + quantity, 0);
  return `${backInStock(units)}: ${list(lines, products)}`;
}

/** Un código que el panel no conoce se muestra tal cual. */
function reasonOf(code: string): string {
  return ORDER_REASONS[code] ?? code;
}

/** `CANCELLED_<motivo>` si se canceló una orden pagada. */
function refundReason(code: string): string {
  return REFUNDS[code] ?? reasonOf(code.replace(/^CANCELLED_/, ''));
}
