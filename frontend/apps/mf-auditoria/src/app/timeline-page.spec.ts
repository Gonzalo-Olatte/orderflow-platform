import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import {
  provideRouter,
  Router,
  withComponentInputBinding,
  withRouterConfig,
} from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { Permission, Permissions, provideApi, Store } from '@orderflow/api';
import { EventUpdate, Live } from '@orderflow/live';
import { Subject } from 'rxjs';
import { routes } from './routes';

const ID = '7f3a1b2c-0000-4000-8000-000000000001';
const OTHER = '8f3a1b2c-0000-4000-8000-000000000002';
const PAGE = `/ordenes/${ID}/auditoria`;
const TIMELINE = `https://audit.test/orders/${ID}/timeline`;
const ORDER_URL = `https://orders.test/orders/${ID}`;
const RECENT = 'https://orders.test/orders?limit=8';
const NOT_YET =
  'Aún no hay eventos de esta orden. Si la acabas de crear, aparecerán en unos segundos.';

const ORDER = {
  order_id: ID,
  status: 'PENDING_PAYMENT',
  created_at: '2026-12-30T15:00:00Z',
  currency: 'CLP',
  total: '20000.00',
  lines: [
    { sku: 'BOT', quantity: 1 },
    { sku: 'TAZ', quantity: 2 },
  ],
};

const event = (event_id: string, event_type: string, occurred_at: string, payload: object) => ({
  event_id,
  event_type,
  event_version: 1,
  position: 1,
  occurred_at,
  recorded_at: occurred_at,
  correlation_id: 'c-1',
  payload,
});
const CREATED = event('e1', 'OrderCreated', '2026-12-30T15:00:07Z', {
  lines: ORDER.lines,
  total: '20000',
  currency: 'CLP',
});
const PAID = event('e2', 'OrderPaid', '2026-12-30T15:05:07Z', {
  total: '20000',
  currency: 'CLP',
  payment_ref: 'WP-1',
});
const FROZEN = event('e3', 'OrderFrozen', '2026-12-30T15:05:07Z', {});

afterEach(() => {
  document.body.replaceChildren();
});

async function setup(url: string, without: readonly Permission[] = []) {
  const channels: Subject<EventUpdate>[] = [];
  const follow = vi.fn((_id: string) => {
    const channel = new Subject<EventUpdate>();
    channels.push(channel);
    return channel;
  });
  TestBed.configureTestingModule({
    providers: [
      provideRouter(
        [
          { path: 'auditoria', children: routes },
          { path: 'ordenes/:id/auditoria', children: routes },
        ],
        withComponentInputBinding({ queryParams: false }),
        withRouterConfig({ paramsInheritanceStrategy: 'always' }),
      ),
      provideApi({ ordersUrl: 'https://orders.test', auditUrl: 'https://audit.test' }),
      provideHttpClientTesting(),
      { provide: Live, useValue: { order: follow } },
    ],
  });
  vi.spyOn(TestBed.inject(Permissions), 'can').mockImplementation(
    (permission) => !without.includes(permission),
  );
  const http = TestBed.inject(HttpTestingController);
  const harness = await RouterTestingHarness.create(url);
  const element = harness.fixture.nativeElement as HTMLElement;
  document.body.append(element);

  const settle = async () => {
    await harness.fixture.whenStable();
    harness.detectChanges();
  };
  const pending = (target: string) =>
    http.match(({ urlWithParams }) => urlWithParams === target).filter((one) => !one.cancelled);
  /** La única petición pendiente a esa dirección. */
  const take = (target: string) => {
    const [call, ...others] = pending(target);
    if (!call || others.length > 0) throw new Error(`Se esperaba una petición a ${target}`);
    return call;
  };
  const text = (node: Element | null | undefined) => node?.textContent.replace(/\s+/g, ' ').trim();
  return {
    element,
    follow,
    settle,
    harness,
    take,
    pending,
    text: (selector: string) => text(element.querySelector(selector)),
    texts: (selector: string) => [...element.querySelectorAll(selector)].map(text),
    url: () => TestBed.inject(Router).url,
    reply: async (target: string, body: object) => {
      take(target).flush(body);
      await settle();
    },
    fail: async (target: string, status: number) => {
      const call = take(target);
      if (status === 0) call.error(new ProgressEvent('error'));
      else call.flush({ error: 'X', detail: 'x' }, { status, statusText: 'Error' });
      await settle();
    },
    click: async (label: string) => {
      const target = [...element.querySelectorAll('button')].find((one) => text(one) === label);
      if (!target) throw new Error(`No hay un botón "${label}"`);
      target.focus();
      target.click();
      await settle();
    },
    live: async (update: object) => {
      channels.at(-1)?.next(update as EventUpdate);
      await settle();
    },
  };
}

describe('línea de tiempo de una orden', () => {
  it('muestra cada evento con su frase, el evento técnico y el JSON completo', async () => {
    const page = await setup(PAGE);
    expect(page.text('h1')).toBe('Auditoría de la orden 7f3a1b2c');
    expect(page.element.querySelector('.skeleton')).not.toBeNull();

    await page.reply(ORDER_URL, ORDER);
    expect(page.texts('aside p')).toEqual(['BOT y 1 más']);
    await page.reply(TIMELINE, { order_id: ID, events: [CREATED, PAID, FROZEN] });
    await page.reply('https://orders.test/products', [{ sku: 'BOT', name: 'Botas' }]);

    expect(page.element.querySelector('.skeleton')).toBeNull();
    expect(page.texts('li h2')).toEqual(['Orden creada', 'Pago aprobado', 'OrderFrozen']);
    expect(page.text('li .body > p')).toBe(
      'Unidades apartadas: 1 × Botas, 2 × TAZ. Total: $20.000.',
    );
    expect(page.texts('li .mono')).toEqual([
      'OrderCreated · 30-12-2026, 12:00:07',
      'OrderPaid · 30-12-2026, 12:05:07',
      'OrderFrozen · 30-12-2026, 12:05:07',
    ]);
    expect(page.texts('.after')).toEqual(['5 min después']);
    expect(JSON.parse(page.element.querySelector('pre')?.textContent ?? '')).toEqual(CREATED);
    expect(page.text('aside .figure')).toBe('$20.000');
    expect(page.texts('aside p')).toEqual(['Botas y 1 más', 'Del primer al último evento: 5 min']);
    expect(page.element.querySelector('aside a')?.getAttribute('href')).toBe(`/ordenes/${ID}`);
    // Lo que ya estaba al abrir no se anuncia ni se anima.
    expect(page.text('[aria-live]')).toBe('');
    expect(page.element.querySelector('.arrived')).toBeNull();
  });

  it('un evento nuevo aparece solo y se anuncia', async () => {
    const page = await setup(PAGE);
    expect(page.follow).toHaveBeenCalledExactlyOnceWith(ID);
    await page.reply(TIMELINE, { events: [CREATED] });
    await page.reply(ORDER_URL, ORDER);
    expect(page.text('aside')).not.toContain('Del primer al último');

    await page.live({ type: 'event' });
    await page.reply(TIMELINE, { events: [CREATED, PAID] });
    await page.reply(ORDER_URL, { ...ORDER, status: 'AWAITING_DISPATCH' });

    expect(page.texts('li h2')).toEqual(['Orden creada', 'Pago aprobado']);
    expect(page.texts('.arrived h2')).toEqual(['Pago aprobado']);
    expect(page.text('[aria-live]')).toBe('Nuevo evento: Pago aprobado');
    expect(page.text('aside of-badge')).toBe('Pagada, por despachar');

    await page.live({ type: 'reload' });
    await page.reply(TIMELINE, { events: [CREATED, PAID] });
    expect(page.texts('.arrived h2')).toEqual(['Pago aprobado']);
  });

  it('relee la orden mientras se paga: soltar un pago no emite eventos', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      const page = await setup(PAGE);
      await page.reply(ORDER_URL, { ...ORDER, payment_in_progress: true });
      const paying = page.text('aside of-badge');

      vi.advanceTimersByTime(5_000);
      await page.fail(ORDER_URL, 503);
      expect(page.text('aside of-badge')).toBe(paying);

      vi.advanceTimersByTime(5_000);
      await page.reply(ORDER_URL, { ...ORDER, payment_in_progress: false });
      expect(page.text('aside of-badge')).not.toBe(paying);

      vi.advanceTimersByTime(5_000);
      expect(page.pending(ORDER_URL)).toHaveLength(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it('un aviso durante una lectura la reemplaza', async () => {
    const page = await setup(PAGE);
    const first = page.take(TIMELINE);
    await page.live({ type: 'reload' });

    expect(first.cancelled).toBe(true);
    await page.reply(TIMELINE, { events: [CREATED] });
    expect(page.texts('li')).toHaveLength(1);
  });

  it('se ve igual aunque orders-inventory no responda', async () => {
    const page = await setup(PAGE);
    await page.fail('https://orders.test/products', 0);
    await page.fail(ORDER_URL, 0);
    await page.reply(TIMELINE, { events: [CREATED] });

    expect(page.text('li .body > p')).toContain('1 × BOT, 2 × TAZ');
    expect(page.element.querySelector('aside')).toBeNull();
    expect(page.element.querySelector('.notice')).toBeNull();
  });

  it('sin permiso para ver la orden no la pide', async () => {
    const page = await setup(PAGE, ['orders:read', 'orders:read_own']);
    await page.reply(TIMELINE, { events: [CREATED] });

    expect(page.pending(ORDER_URL)).toEqual([]);
    expect(page.texts('li')).toHaveLength(1);
  });

  it('una orden recién creada aparece cuando llega su primer evento', async () => {
    const page = await setup(PAGE);
    await page.fail(TIMELINE, 404);
    expect(page.text('of-state-message p')).toBe(NOT_YET);
    expect(page.element.querySelector('img')?.getAttribute('src')).toBe(
      '/assets/brand/empty-timeline.svg',
    );

    await page.live({ type: 'reload' });
    await page.reply(TIMELINE, { events: [CREATED] });

    expect(page.texts('li h2')).toEqual(['Orden creada']);
    expect(page.text('[aria-live]')).toBe('Nuevo evento: Orden creada');
  });

  it('si los eventos no llegan, "Reintentar" vuelve a leer y a suscribirse', async () => {
    const page = await setup(PAGE);
    await page.fail('https://orders.test/products', 0);
    await page.fail(TIMELINE, 404);
    await page.live({ type: 'unavailable', code: 'order_not_found' });
    expect(page.pending(TIMELINE)).toEqual([]);
    expect(page.text('of-state-message p')).toBe(NOT_YET);

    await page.click('Reintentar');
    expect(page.follow).toHaveBeenCalledTimes(2);
    expect(document.activeElement?.localName).toBe('of-order-timeline');
    await page.reply(TIMELINE, { events: [CREATED] });
    await page.reply('https://orders.test/products', [{ sku: 'BOT', name: 'Botas' }]);
    expect(page.text('li .body > p')).toContain('1 × Botas');
    expect(page.texts('li')).toHaveLength(1);
  });

  it.each([
    [503, 'La auditoría no está disponible en este momento.'],
    [0, 'No hay conexión con el servidor'],
    [500, 'No pudimos completar la operación. Intenta de nuevo en unos segundos.'],
  ])('un error %i se explica, con la ilustración de la tienda', async (status, message) => {
    const page = await setup(PAGE);
    vi.spyOn(TestBed.inject(Store), 'brand').mockReturnValue({
      images: { error: '/error-propio.svg', empty_timeline: '/vacio-propio.svg' },
    } as ReturnType<Store['brand']>);
    await page.fail(TIMELINE, status);

    expect(page.text('of-state-message p')).toBe(message);
    expect(page.element.querySelector('img')?.getAttribute('src')).toBe('/error-propio.svg');
    await page.click('Reintentar');
    await page.fail(TIMELINE, 404);
    expect(page.element.querySelector('img')?.getAttribute('src')).toBe('/vacio-propio.svg');
  });

  it('sin la marca de la tienda usa la ilustración de error de OrderFlow', async () => {
    const page = await setup(PAGE);
    await page.fail(TIMELINE, 503);
    expect(page.element.querySelector('img')?.getAttribute('src')).toBe('/assets/brand/error.svg');
  });

  it('si falla al actualizar conserva los eventos y avisa', async () => {
    const page = await setup(PAGE);
    await page.reply(TIMELINE, { events: [CREATED] });
    await page.live({ type: 'event' });
    await page.fail(TIMELINE, 503);

    expect(page.texts('li')).toHaveLength(1);
    expect(page.text('.notice span')).toBe(
      'No pudimos actualizar la línea de tiempo: puede faltar lo último. La auditoría no está disponible en este momento.',
    );
    await page.click('Reintentar');
    await page.reply(TIMELINE, { events: [CREATED, PAID] });
    expect(page.texts('li')).toHaveLength(2);
    expect(page.element.querySelector('.notice')).toBeNull();
  });

  it('avisa si los eventos nuevos no llegarán en vivo', async () => {
    const page = await setup(PAGE);
    await page.reply(TIMELINE, { events: [CREATED] });
    await page.live({ type: 'unavailable', code: 'too_many_subscriptions' });
    expect(page.text('.notice span')).toBe('Los eventos nuevos de esta orden no llegan en vivo.');

    await page.click('Volver a conectar');
    expect(page.follow).toHaveBeenCalledTimes(2);
    expect(page.element.querySelector('.notice')).toBeNull();
  });

  it('al pasar a otra orden no queda nada de la anterior', async () => {
    const page = await setup(PAGE);
    await page.reply(TIMELINE, { events: [CREATED] });
    await page.harness.navigateByUrl(`/ordenes/${OTHER}/auditoria`);
    await page.settle();

    expect(page.text('h1')).toBe('Auditoría de la orden 8f3a1b2c');
    expect(page.texts('li')).toEqual([]);
    expect(page.follow).toHaveBeenLastCalledWith(OTHER);
  });
});

describe('buscador de auditoría', () => {
  const submit = (element: HTMLElement, value: string) => {
    const input = element.querySelector('input');
    if (!input) throw new Error('No hay un buscador');
    input.value = value;
    input.dispatchEvent(new Event('input'));
    element
      .querySelector('form')
      ?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
  };

  it('ofrece las órdenes recientes', async () => {
    const page = await setup('/auditoria');
    expect(page.text('h1')).toBe('Auditoría');
    expect(page.element.querySelector('.skeleton')).not.toBeNull();
    await page.reply('https://orders.test/products', [{ sku: 'BOT', name: 'Botas' }]);
    await page.reply(RECENT, { orders: [ORDER], next_after: null });

    expect(page.texts('.recent a')).toEqual([
      '7f3a1b2c · 30-12-2026, 12:00 Botas y 1 másPendiente de pago',
    ]);
    expect(page.element.querySelector('.recent a')?.getAttribute('href')).toBe(PAGE);
  });

  it('abre la orden de un número completo, y explica uno que no lo es', async () => {
    const page = await setup('/auditoria');
    submit(page.element, '7f3a');
    await page.settle();
    expect(page.url()).toBe('/auditoria');
    expect(page.text('#number-help')).toContain('Ese no es un número de orden completo');
    expect(page.element.querySelector('input')?.getAttribute('aria-invalid')).toBe('true');

    submit(page.element, ` ${ID.toUpperCase()} `);
    await page.settle();
    expect(page.url()).toBe(PAGE);
    expect(page.text('h1')).toBe('Auditoría de la orden 7f3a1b2c');
  });

  it('si no se pueden leer las recientes el buscador sigue, y se puede reintentar', async () => {
    const page = await setup('/auditoria');
    await page.fail(RECENT, 0);
    expect(page.text('.notice span')).toBe(
      'No pudimos leer las órdenes recientes. No hay conexión con el servidor',
    );
    expect(page.element.querySelector('form')).not.toBeNull();

    await page.click('Reintentar');
    await page.reply(RECENT, { orders: [], next_after: null });
    expect(page.text('.empty')).toBe('Aún no hay órdenes');
  });

  it('sin permiso para ver órdenes queda solo el buscador', async () => {
    const page = await setup('/auditoria', ['orders:read', 'orders:read_own']);

    expect(page.pending(RECENT)).toEqual([]);
    expect(page.texts('h2')).toEqual([]);
    expect(page.element.querySelector('form')).not.toBeNull();
  });
});

it.each(['/auditoria', PAGE])('sin su permiso %s no muestra nada', async (url) => {
  const page = await setup(url, ['orders:read_timeline']);

  expect(page.text('of-state-message')).toBe('AuditoríaTu cuenta no puede ver la auditoría.');
  expect(page.follow).not.toHaveBeenCalled();
  expect(page.pending(TIMELINE)).toEqual([]);
});
