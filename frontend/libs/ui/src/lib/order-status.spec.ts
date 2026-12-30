import type { OrderOut, Store } from '@orderflow/api';
import { backInStock, createdNotice, STATUSES, statusView } from '@orderflow/ui';

it('con un pago en curso el estado lo dice', () => {
  const order = { status: 'PENDING_PAYMENT' } as OrderOut;

  expect(statusView(order)).toBe(STATUSES.PENDING_PAYMENT);
  expect(statusView({ ...order, payment_in_progress: true }).label).toBe('Confirmando pago');
});

it('las unidades que vuelven al stock concuerdan en número', () => {
  expect(backInStock(1)).toBe('1 unidad volvió al stock');
  expect(backInStock(3)).toBe('3 unidades volvieron al stock');
});

it('el aviso de la orden creada dice hasta cuándo pagarla, salvo que ya no se pueda', () => {
  const store = { deadline: () => 'de las 18:40' } as unknown as Store;
  const order = { status: 'PENDING_PAYMENT' } as OrderOut;

  expect(createdNotice(order, store)).toBe('Orden creada. Págala antes de las 18:40');
  expect(createdNotice({ ...order, status: 'CANCELLED' }, store)).toBe(
    'La orden ya estaba creada: Cancelada',
  );
});
