import { TestBed } from '@angular/core/testing';
import { OrderOut, provideApi, Store } from '@orderflow/api';
import { deadline, noteOf, remaining, STATUSES, statusView } from './order-view';

/** 22:00 del 30-12 en Chile; en UTC ya es 31. */
const NOW = '2026-12-31T01:00:00Z';

const ORDER: OrderOut = {
  order_id: '7f3a1b2c-0000-4000-8000-000000000001',
  status: 'PENDING_PAYMENT',
  created_at: NOW,
  pay_until: '2026-12-31T01:20:00Z',
  seconds_left: 1200,
  currency: 'CLP',
  total: '30000.00',
  lines: [
    { sku: 'A', quantity: 2, unit_price: '10000.00', subtotal: '20000.00' },
    { sku: 'B', quantity: 1, unit_price: '10000.00', subtotal: '10000.00' },
  ],
};

beforeEach(() => {
  vi.useFakeTimers({ now: new Date(NOW) });
  TestBed.configureTestingModule({
    providers: [provideApi({ ordersUrl: 'https://orders.test', auditUrl: 'https://audit.test' })],
  });
});

afterEach(() => {
  vi.useRealTimers();
});

describe('el plazo o el motivo de cada estado', () => {
  it.each<[string, Partial<OrderOut>, string]>([
    ['espera el pago', {}, 'Pagar antes de las 22:20'],
    [
      'espera el pago hasta mañana',
      { pay_until: '2026-12-31T03:10:00Z' },
      'Pagar antes del 31-12-2026, 00:10',
    ],
    ['pago en curso', { payment_in_progress: true }, 'Esperando la respuesta de la pasarela'],
    ['pagada', { status: 'AWAITING_DISPATCH' }, 'Lista para preparar'],
    [
      'en despacho',
      { status: 'IN_DISPATCH', courier: 'Starken', tracking_number: 'S-1' },
      'Starken · S-1',
    ],
    // El plazo termina en la medianoche que cierra el 9 de enero en Chile.
    [
      'entregada, con retracto',
      { status: 'DELIVERED', retract_until: '2027-01-10T03:00:00Z' },
      'Retracto hasta el 09-01-2027, 23:59',
    ],
    [
      'entregada, sin retracto',
      { status: 'DELIVERED', retract_until: NOW },
      'El retracto venció el 30-12-2026',
    ],
    [
      'nadie recibió',
      { status: 'DELIVERY_FAILED', delivery_failure_reason: 'UNREACHABLE' },
      'No se encontró al cliente: vuelve a la bodega',
    ],
    [
      'perdida',
      { status: 'DELIVERY_FAILED', delivery_failure_reason: 'LOST' },
      'El courier perdió el paquete: reembolso solicitado',
    ],
    ['en devolución', { status: 'RETURN_PENDING' }, 'Retracto: falta recibir el producto'],
    ['devuelta por retracto', { status: 'RETURNED' }, 'Por retracto: reembolso solicitado'],
    [
      'devuelta por rechazo',
      { status: 'RETURNED', delivery_failure_reason: 'REFUSED' },
      'El cliente lo rechazó: reembolso solicitado',
    ],
    [
      'sin pago a tiempo',
      { status: 'CANCELLED', cancel_reason: 'PAYMENT_EXPIRED' },
      'No se pagó a tiempo: 3 unidades volvieron al stock',
    ],
  ])('%s', (_, change, note) => {
    expect(noteOf({ ...ORDER, ...change }, TestBed.inject(Store))).toBe(note);
  });
});

it('con un pago en curso el estado lo dice', () => {
  expect(statusView(ORDER)).toBe(STATUSES.PENDING_PAYMENT);
  expect(statusView({ ...ORDER, payment_in_progress: true }).label).toBe('Confirmando pago');
});

it('hoy se decide con la fecha de Chile, no con la del equipo', () => {
  expect(deadline('2026-12-30T12:00:00Z', TestBed.inject(Store))).toBe('de las 09:00');
});

it.each([
  [0, '0:00'],
  [65, '1:05'],
  [3599, '59:59'],
  [3600, '1 h 0 min'],
  [6125, '1 h 42 min'],
])('%i segundos se leen %s', (seconds, text) => {
  expect(remaining(seconds)).toBe(text);
});
