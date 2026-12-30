import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { Products, provideApi, Store, TimelineEvent } from '@orderflow/api';
import { elapsed, eventView } from './order-event';

const LINES = [
  { sku: 'BOT', quantity: 1, unit_price: '10000' },
  { sku: 'TAZ', quantity: 2, unit_price: '5000' },
];
const MONEY = { total: '20000', currency: 'CLP' };

function event(event_type: string, payload: object = {}, occurred_at = '2026-12-30T15:00:00Z') {
  return { event_id: event_type, event_type, occurred_at, payload } as TimelineEvent;
}

function view(one: TimelineEvent) {
  return eventView(one, TestBed.inject(Store), TestBed.inject(Products));
}

beforeEach(() => {
  TestBed.configureTestingModule({
    providers: [
      provideApi({ ordersUrl: 'https://orders.test', auditUrl: 'https://audit.test' }),
      provideHttpClientTesting(),
    ],
  });
  TestBed.inject(Products).load();
  TestBed.inject(HttpTestingController)
    .expectOne('https://orders.test/products')
    .flush([{ sku: 'BOT', name: 'Botas' }]);
});

it.each<[string, object, string, string]>([
  [
    'OrderCreated',
    { lines: LINES, ...MONEY },
    'Orden creada',
    'Unidades apartadas: 1 × Botas, 2 × TAZ. Total: $20.000.',
  ],
  [
    'OrderPaid',
    { ...MONEY, payment_ref: 'WP-1' },
    'Pago aprobado',
    'La pasarela confirmó $20.000. Pago WP-1.',
  ],
  [
    'OrderDispatched',
    { courier: 'Starken', tracking_number: 'S-1' },
    'Despachada',
    'Salió de la bodega con Starken, seguimiento S-1.',
  ],
  [
    'OrderDelivered',
    // La medianoche que cierra el 9 de enero en Chile.
    { retract_until: '2027-01-10T03:00:00Z' },
    'Entregada',
    'El cliente puede retractarse hasta el 09-01-2027, 23:59.',
  ],
  ['OrderRetracted', {}, 'Retracto aceptado', 'El cliente debe devolver el producto.'],
  [
    'OrderDeliveryFailed',
    { reason: 'LOST' },
    'No se pudo entregar',
    'El courier perdió el paquete.',
  ],
  [
    'OrderReturned',
    { returned: LINES },
    'Devolución recibida',
    '3 unidades volvieron al stock: 1 × Botas, 2 × TAZ.',
  ],
  [
    'OrderCancelled',
    { reason: 'PAYMENT_EXPIRED', released: LINES.slice(0, 1) },
    'Cancelada',
    'No se pagó a tiempo. 1 unidad volvió al stock: 1 × Botas.',
  ],
  [
    'RefundRequested',
    { amount: '20000', currency: 'CLP', reason: 'RETRACT' },
    'Reembolso solicitado',
    'Hay que devolver $20.000. Motivo: Retracto.',
  ],
  [
    'RefundRequested',
    { amount: '20000', currency: 'CLP', reason: 'CANCELLED_STORE' },
    'Reembolso solicitado',
    'Hay que devolver $20.000. Motivo: Cancelada por la tienda.',
  ],
])('%s con %o se lee "%s"', (type, payload, label, sentence) => {
  expect(view(event(type, payload))).toMatchObject({ label, sentence });
});

it('un motivo que el panel no conoce se muestra con su código', () => {
  expect(view(event('OrderDeliveryFailed', { reason: 'STOLEN' })).sentence).toBe('STOLEN.');
});

it('un evento desconocido o sin sus datos se muestra sin frase', () => {
  expect(view(event('OrderFrozen'))).toMatchObject({ label: 'OrderFrozen', sentence: '' });
  expect(view(event('OrderPaid', { total: '1' }))).toMatchObject({
    label: 'Pago aprobado',
    sentence: '',
  });
});

it.each([
  ['2026-12-30T15:00:00.900Z', ''],
  ['2026-12-30T14:00:00Z', ''],
  ['2026-12-30T15:00:42Z', '42 s'],
  ['2026-12-30T15:03:10Z', '3 min'],
  ['2026-12-30T17:05:00Z', '2 h 5 min'],
  ['2027-01-03T16:30:00Z', '4 d 1 h'],
])('desde las 15:00:00 hasta %s pasan "%s"', (until, text) => {
  expect(elapsed(event('OrderCreated'), event('OrderPaid', {}, until))).toBe(text);
});
