import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router, withComponentInputBinding } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import { OrderOut, Permission, Permissions, provideApi, Store } from '@orderflow/api';
import { EventUpdate, Live } from '@orderflow/live';
import { Toasts } from '@orderflow/ui';
import { Subject } from 'rxjs';
import { POLL_MS } from './order-data';
import { ACTIONS } from './order-view';
import { routes } from './routes';

/** 12:00 en Chile. */
const NOW = '2026-12-30T15:00:00Z';
const ORDERS = 'https://orders.test/orders';
const PRODUCT = {
  sku: 'BOT',
  name: 'Botas',
  price: '10000.00',
  currency: 'CLP',
  on_hand: 9,
  reserved: 0,
  available: 9,
};
const line = (sku: string, quantity = 1) => ({
  sku,
  quantity,
  unit_price: '10000.00',
  subtotal: `${String(quantity * 10000)}.00`,
});

const idOf = (number: number) => `${String(number).repeat(8)}-0000-4000-8000-000000000000`;
function order(number: number, change: Partial<OrderOut> = {}): OrderOut {
  return {
    order_id: idOf(number),
    status: 'PENDING_PAYMENT',
    created_at: NOW,
    pay_until: '2026-12-30T15:20:00Z',
    seconds_left: 1200,
    currency: 'CLP',
    total: '10000.00',
    lines: [line('BOT')],
    ...change,
  };
}
const PAID: Partial<OrderOut> = {
  status: 'AWAITING_DISPATCH',
  payment_ref: 'WP-1',
  seconds_left: null,
};
const SENT: Partial<OrderOut> = {
  ...PAID,
  status: 'IN_DISPATCH',
  courier: 'Starken',
  tracking_number: 'S-1',
};
const DELIVERED: Partial<OrderOut> = {
  ...SENT,
  status: 'DELIVERED',
  retract_until: '2027-01-10T03:00:00Z',
};
const CANCELLED: Partial<OrderOut> = {
  status: 'CANCELLED',
  cancel_reason: 'CUSTOMER',
  seconds_left: null,
};

const FAILED: Partial<OrderOut> = {
  ...SENT,
  status: 'DELIVERY_FAILED',
  delivery_failure_reason: 'REFUSED',
};

let showModal: PropertyDescriptor | undefined;
const scrollIntoView = vi.fn();

beforeAll(async () => {
  // Las vistas se descargan aparte: con el reloj detenido, ya tienen que estar.
  await import('./orders-page');
});

beforeEach(() => {
  vi.useFakeTimers({ now: new Date(NOW) });
  localStorage.clear();
  sessionStorage.clear();
  scrollIntoView.mockClear();
  // jsdom no implementa showModal ni scrollIntoView.
  showModal = Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, 'showModal');
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  HTMLElement.prototype.scrollIntoView = scrollIntoView;
});

afterEach(() => {
  if (showModal) Object.defineProperty(HTMLDialogElement.prototype, 'showModal', showModal);
  else Reflect.deleteProperty(HTMLDialogElement.prototype, 'showModal');
  Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView');
  document.body.replaceChildren();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

interface Options {
  readonly url?: string;
  readonly without?: readonly Permission[];
  /** Los únicos permisos que tiene, en vez de todos. */
  readonly only?: readonly Permission[];
}

interface Failure {
  readonly status: number;
  readonly error?: string;
  readonly detail?: string;
}

async function setup({ url = '/ordenes', without = [], only }: Options = {}) {
  const channels: Subject<EventUpdate>[] = [];
  const follow = vi.fn((_id: string) => {
    const channel = new Subject<EventUpdate>();
    channels.push(channel);
    return channel;
  });
  TestBed.configureTestingModule({
    providers: [
      provideRouter(
        [{ path: 'ordenes', children: routes }],
        withComponentInputBinding({ queryParams: false }),
      ),
      provideApi({ ordersUrl: 'https://orders.test', auditUrl: 'https://audit.test' }),
      provideHttpClientTesting(),
      { provide: Live, useValue: { order: follow } },
    ],
  });
  vi.spyOn(TestBed.inject(Permissions), 'can').mockImplementation((permission) =>
    only ? only.includes(permission) : !without.includes(permission),
  );
  const http = TestBed.inject(HttpTestingController);
  const harness = await RouterTestingHarness.create();
  const element = harness.fixture.nativeElement as HTMLElement;
  document.body.append(element);

  const settle = async (ms = 1) => {
    await vi.advanceTimersByTimeAsync(ms);
    harness.detectChanges();
    await vi.advanceTimersByTimeAsync(0);
    harness.detectChanges();
  };
  await harness.navigateByUrl(url);
  await settle();

  const pending = (method: string, target: string) =>
    http
      .match((request) => request.method === method && request.urlWithParams === target)
      .filter(({ cancelled }) => !cancelled);
  /** Responde la única petición pendiente a esa dirección, y entrega lo que envió. */
  const reply = async (method: string, target: string, answer: object) => {
    const [call, ...others] = pending(method, target);
    if (!call || others.length > 0) throw new Error(`Se esperaba una petición ${method} ${target}`);
    call.flush(answer);
    await settle();
    return call.request.body as unknown;
  };
  const fail = async (method: string, target: string, { status, ...body }: Failure) => {
    const [call] = pending(method, target);
    if (!call) throw new Error(`Se esperaba una petición ${method} ${target}`);
    if (status === 0) call.error(new ProgressEvent('error'));
    else call.flush(body, { status, statusText: 'Error' });
    await settle();
  };
  const text = (node: Element | null | undefined) => node?.textContent.replace(/\s+/g, ' ').trim();
  const find = (label: string) =>
    [...element.querySelectorAll<HTMLElement>('button, a')].find((one) => text(one) === label);
  const button = (label: string) => {
    const found = find(label);
    if (!found) throw new Error(`No hay un botón "${label}"`);
    return found;
  };
  const texts = (selector: string) => [...element.querySelectorAll(selector)].map(text);
  const read = (one: OrderOut) => reply('GET', `${ORDERS}/${one.order_id}`, one);
  const list = (orders: readonly OrderOut[], query = '', next_after: string | null = null) =>
    reply('GET', `${ORDERS}${query}`, { orders, next_after });
  const products = async () => {
    await reply('GET', 'https://orders.test/products', [PRODUCT]);
    await reply('GET', 'https://audit.test/catalog/products?limit=100', {
      products: [{ sku: 'BOT', image: { url: '/botas.webp', alt: 'Botas' }, attributes: {} }],
      next_after: null,
    });
  };
  return {
    element,
    settle,
    pending,
    reply,
    fail,
    button,
    find,
    texts,
    read,
    list,
    products,
    follow,
    text: (selector: string) => text(element.querySelector(selector)),
    url: () => TestBed.inject(Router).url,
    toasts: () =>
      TestBed.inject(Toasts)
        .visible()
        .map((toast) => toast.text),
    actions: () => texts('.actions > *'),
    click: async (label: string) => {
      const target = button(label);
      target.focus();
      target.click();
      await settle();
    },
    submit: async () => {
      element
        .querySelector('dialog form')
        ?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
      await settle();
    },
    /** Muestra una sola orden, ya leída. */
    show: async (one: OrderOut) => {
      await products();
      await list([one]);
      await read(one);
    },
    live: async (update: object) => {
      channels.at(-1)?.next(update as EventUpdate);
      await settle();
    },
  };
}

describe('lista de órdenes', () => {
  it('muestra cada orden con sus productos, su estado y su plazo, y el detalle de la primera', async () => {
    const page = await setup();
    expect(page.text('h1')).toBe('Órdenes');
    expect(page.element.querySelector('.list .skeleton')).not.toBeNull();

    await page.list([
      order(1),
      order(2, { ...SENT, lines: [line('BOT'), line('TAZ'), line('X'), line('Y')] }),
      order(3, { ...CANCELLED, lines: [] }),
    ]);
    expect(page.element.querySelector('.detail')).not.toBeNull();
    await page.products();

    expect(page.texts('.order .what b')).toEqual(['Botas', 'Botas y 3 más', '']);
    expect(page.texts('.order .what .small')[0]).toBe('11111111 · 30-12-2026, 12:00');
    expect(page.texts('.order of-badge')).toEqual([
      'Pendiente de pago',
      'En despacho',
      'Cancelada',
    ]);
    expect(page.texts('.order .state .small').slice(0, 2)).toEqual([
      'Pagar antes de las 12:20',
      'Starken · S-1',
    ]);
    expect(page.element.querySelectorAll('.order:nth-of-type(2) .photos img')).toHaveLength(3);
    expect(page.element.querySelector('.order img')?.getAttribute('src')).toBe('/botas.webp');
    expect(page.element.querySelectorAll('.order[aria-current]')).toHaveLength(1);
    expect(page.text('#order-number')).toBe('11111111');
    expect(scrollIntoView).not.toHaveBeenCalled();
  });

  it('sin los nombres ni las fotos muestra el SKU', async () => {
    const page = await setup();
    await page.list([order(1)]);
    await page.fail('GET', 'https://orders.test/products', { status: 500 });
    await page.fail('GET', 'https://audit.test/catalog/products?limit=100', { status: 500 });

    expect(page.texts('.order .what b')).toEqual(['BOT']);
  });

  it('al elegir otra orden conserva la lista y sus filtros', async () => {
    const page = await setup({ url: '/ordenes?estado=PENDING_PAYMENT' });
    await page.list([order(1), order(2)], '?status=PENDING_PAYMENT');

    page.element.querySelectorAll<HTMLElement>('.order')[1]?.click();
    await page.settle();
    await page.read(order(2));

    expect(page.url()).toBe(`/ordenes/${idOf(2)}?estado=PENDING_PAYMENT`);
    expect(page.text('#order-number')).toBe('22222222');
    expect(page.pending('GET', `${ORDERS}?status=PENDING_PAYMENT`)).toEqual([]);
    expect(scrollIntoView).toHaveBeenCalledOnce();
  });

  it('filtra por grupo y por estado, con el filtro en la dirección', async () => {
    const page = await setup({ url: '/ordenes?estado=NO_EXISTE' });
    await page.list([]);
    const on = () => page.texts('[aria-pressed="true"]');
    expect(on()).toEqual(['Todas']);
    expect(page.text('.empty')).toBe('Aún no hay órdenesCrear orden');

    await page.click('Pasadas');
    expect(page.url()).toBe('/ordenes?estado=DELIVERED&estado=RETURNED&estado=CANCELLED');
    expect(on()).toEqual(['Pasadas', 'Entregada', 'Devuelta', 'Cancelada']);
    await page.click('Devuelta');
    await page.click('Cancelada');
    await page.click('En despacho');
    await page.list([], '?status=IN_DISPATCH&status=DELIVERED');

    expect(on()).toEqual(['En despacho', 'Entregada']);
    expect(page.text('.empty')).toBe('Ninguna orden está en ese estado.');
  });

  it('un cliente ve sus órdenes, sin los filtros de la tienda', async () => {
    const page = await setup({ without: ['orders:read', 'orders:create_own'] });
    await page.list([]);

    expect(page.text('h1')).toBe('Mis órdenes');
    expect(page.texts('[aria-pressed]')).toEqual(['Todas', 'Activas', 'Pasadas']);
    expect(page.text('.empty')).toBe('Aún no hay órdenes');
    expect(page.find('Crear orden')).toBeUndefined();
  });

  it('avanza y retrocede por páginas', async () => {
    const page = await setup();
    const disabled = (label: string) => page.button(label).getAttribute('aria-disabled');
    await page.list([order(1)], '', 'c1');
    expect(page.text('.pages [role=status]')).toBe('Página 1');
    expect(disabled('Anterior')).toBe('true');
    await page.click('Anterior');

    await page.click('Siguiente');
    expect(disabled('Siguiente')).toBe('true');
    await page.click('Siguiente');
    await page.click('Anterior');
    await page.list([order(2)], '?after=c1', 'c2');
    await page.click('Siguiente');
    await page.list([order(3)], '?after=c2');

    expect(page.text('.pages [role=status]')).toBe('Página 3');
    expect(disabled('Siguiente')).toBe('true');
    await page.click('Siguiente');
    await page.click('Anterior');
    await page.list([order(2)], '?after=c1', 'c2');
    expect(page.text('.pages [role=status]')).toBe('Página 2');
    expect(page.text('#order-number')).toBe('22222222');
  });

  it('si no se puede leer lo dice, y "Reintentar" pide la misma página', async () => {
    const page = await setup();
    await page.fail('GET', ORDERS, { status: 0 });
    expect(page.text('of-state-message p')).toBe('No hay conexión con el servidor');

    await page.click('Reintentar');
    await page.list([order(1)], '', 'c1');
    await page.click('Siguiente');
    await page.fail('GET', `${ORDERS}?after=c1`, { status: 500 });
    expect(page.text('.notices')).toContain('la lista puede ser antigua');
    expect(page.text('.pages [role=status]')).toBe('Página 1');

    await page.click('Reintentar');
    await page.list([order(2)], '?after=c1');
    expect(page.text('.notices')).toBe('');
    await page.click('Actualizar');
    await page.list([order(2)], '?after=c1');
    expect(page.text('.pages [role=status]')).toBe('Página 2');
  });

  it('si falla la lista, la orden elegida se puede ver y pagar igual', async () => {
    const page = await setup({ url: `/ordenes/${idOf(1)}` });
    await page.read(order(1));
    await page.click('Pagar');
    await page.fail('GET', ORDERS, { status: 0 });

    expect(page.text('.notices span')).toBe(
      'No pudimos leer las demás órdenes. No hay conexión con el servidor',
    );
    expect(page.element.querySelector('.list .skeleton')).toBeNull();
    expect(page.text('#order-number')).toBe('11111111');
    expect(page.element.querySelector('dialog')).not.toBeNull();
  });

  it('un cambio durante la lectura de la lista no se pierde', async () => {
    const page = await setup();
    await page.show(order(1));
    await page.click('Actualizar');
    await page.live({ type: 'event' });
    await page.read(order(1, CANCELLED));
    await page.list([order(1)]);
    expect(page.texts('.order of-badge')).toEqual(['Cancelada']);

    await page.click('Actualizar');
    await page.list([order(1, PAID)]);
    expect(page.texts('.order of-badge')).toEqual(['Pagada, por despachar']);
  });

  it('al actualizar no cambia de orden mientras siga en la página', async () => {
    const page = await setup();
    await page.show(order(1));
    await page.click('Cancelar');
    await page.click('Actualizar');
    await page.list([order(2), order(1)]);
    expect(page.text('#order-number')).toBe('11111111');
    expect(page.text('dialog .small')).toBe('Orden 11111111');

    await page.click('Actualizar');
    await page.list([order(2)]);
    expect(page.text('#order-number')).toBe('22222222');
  });

  it('entre un filtro y otro no dice que no hay órdenes ni cambia de página', async () => {
    const page = await setup({ url: '/ordenes?estado=CANCELLED' });
    await page.list([], '?status=CANCELLED');
    await page.click('Todas');
    expect(page.element.querySelector('.empty')).toBeNull();
    expect(page.element.querySelector('.list .skeleton')).not.toBeNull();
    await page.fail('GET', ORDERS, { status: 500 });
    expect(page.element.querySelector('.list .skeleton, .empty')).toBeNull();

    await page.click('Reintentar');
    await page.list([order(1)], '', 'c1');
    await page.click('Cancelada');
    await page.fail('GET', `${ORDERS}?status=CANCELLED`, { status: 500 });
    expect(page.button('Siguiente').getAttribute('aria-disabled')).toBe('true');
    await page.click('Siguiente');
    expect(page.pending('GET', `${ORDERS}?status=CANCELLED&after=c1`)).toEqual([]);
  });

  it('elegir la orden que ya se mostraba también la acerca', async () => {
    const page = await setup();
    await page.show(order(1));
    expect(scrollIntoView).not.toHaveBeenCalled();
    page.element.querySelector<HTMLElement>('.order')?.click();
    await page.settle();

    expect(page.url()).toBe(`/ordenes/${idOf(1)}`);
    expect(scrollIntoView).toHaveBeenCalledOnce();
  });

  it('usa las ilustraciones de la tienda', async () => {
    const page = await setup();
    void TestBed.inject(Store).load();
    await page.reply('GET', 'https://audit.test/tenants/default/brand', {
      colors: {},
      images: { error: '/error.svg', empty_orders: '/vacio.svg' },
    });
    await page.fail('GET', ORDERS, { status: 500 });
    expect(page.element.querySelector('img')?.getAttribute('src')).toBe('/error.svg');

    await page.click('Reintentar');
    await page.list([]);
    expect(page.element.querySelector('img')?.getAttribute('src')).toBe('/vacio.svg');
  });
});

describe('detalle de la orden', () => {
  it('muestra las líneas, el total, el pago y el despacho', async () => {
    const page = await setup();
    await page.show(order(1, { ...DELIVERED, lines: [line('BOT', 2)], total: '20000.00' }));

    expect(page.text('.stamp')).toBe('Entregada');
    expect(page.text('.line')).toBe('Botas 2 × $10.000 $20.000');
    expect(page.text('.sum strong')).toBe('$20.000');
    expect(page.texts('dd')).toEqual(['WP-1', 'Starken · S-1']);
    expect(page.texts('ol .reached')).toHaveLength(4);
    expect(page.text('ol [aria-current=step]')).toBe('Entregada');
    expect(page.button('Ver auditoría').getAttribute('href')).toBe(`/ordenes/${idOf(1)}/auditoria`);
  });

  it.each<[string, Partial<OrderOut>, string[]]>([
    ['pendiente de pago', {}, ['Pagar', 'Cancelar']],
    ['con el plazo cumplido', { seconds_left: 0 }, ['Cancelar']],
    ['sin cuenta regresiva', { seconds_left: null }, ['Cancelar']],
    ['con un pago en curso', { payment_in_progress: true }, []],
    ['pagada', PAID, ['Despachar', 'Cancelar']],
    ['en despacho', SENT, ['Marcar entregada', 'Registrar entrega fallida']],
    ['entregada', DELIVERED, ['Retracto']],
    ['entregada, sin plazo de retracto', { ...DELIVERED, retract_until: NOW }, []],
    [
      'no entregada',
      { ...SENT, status: 'DELIVERY_FAILED', delivery_failure_reason: 'REFUSED' },
      ['Recibir devolución', 'Registrar pérdida'],
    ],
    [
      'perdida',
      { ...SENT, status: 'DELIVERY_FAILED', delivery_failure_reason: 'LOST' },
      ['Recibir devolución'],
    ],
    ['en devolución', { ...DELIVERED, status: 'RETURN_PENDING' }, ['Recibir devolución']],
    ['devuelta', { ...DELIVERED, status: 'RETURNED' }, []],
    ['cancelada', CANCELLED, []],
  ])('%s solo ofrece lo que se puede hacer', async (_, change, actions) => {
    const page = await setup();
    await page.show(order(1, change));

    expect(page.actions()).toEqual([...actions, 'Ver auditoría']);
  });

  it.each<[string, Permission, Partial<OrderOut>]>([
    ['Pagar', 'orders:pay_own', {}],
    ['Cancelar', 'orders:cancel', PAID],
    ['Cancelar', 'orders:cancel_own', PAID],
    ['Despachar', 'orders:dispatch', PAID],
    ['Marcar entregada', 'orders:deliver', SENT],
    ['Registrar entrega fallida', 'orders:fail_delivery', SENT],
    ['Registrar pérdida', 'orders:fail_delivery', FAILED],
    ['Recibir devolución', 'orders:receive_return', FAILED],
    ['Retracto', 'orders:retract_own', DELIVERED],
    ['Ver auditoría', 'orders:read_timeline', CANCELLED],
  ])('%s: basta %s, y sin permiso no aparece', async (label, permission, change) => {
    const allowed = await setup({ only: [permission] });
    await allowed.show(order(1, change));
    expect(allowed.actions()).toEqual([label]);
    TestBed.resetTestingModule();

    const same = Object.values(ACTIONS).find((action) => action.label === label)?.any;
    const denied = await setup({ without: same ?? [permission] });
    await denied.show(order(1, change));
    expect(denied.actions()).not.toContain(label);
  });

  it('cuenta lo que queda para pagar y al vencer vuelve a leer', async () => {
    const page = await setup();
    await page.show(order(1, { seconds_left: 602 }));
    const announced = () => page.text('[aria-live=polite]');
    expect(page.text('.sum .small')).toBe('Quedan 10:02');
    expect(announced()).toBe('');

    await page.settle(4_000);
    expect(page.text('.sum .small')).toBe('Quedan 9:59');
    expect(announced()).toBe('Quedan menos de 10 minutos para pagar');
    await page.settle(540_000);
    expect(announced()).toBe('Queda menos de un minuto para pagar');
    expect(page.pending('GET', `${ORDERS}/${idOf(1)}`)).toEqual([]);

    await page.settle(60_000);
    expect(page.text('.sum .small')).toBe('Venciendo…');
    await page.settle(POLL_MS);
    await page.read(order(1, { ...CANCELLED, cancel_reason: 'PAYMENT_EXPIRED' }));
    expect(page.text('.sum .tone')).toBe('No se pagó a tiempo: 1 unidad volvió al stock');
    expect(page.toasts()).toEqual(['Orden 11111111: Cancelada']);
  });

  it('mientras se confirma un pago relee la orden cada pocos segundos', async () => {
    const page = await setup();
    await page.show(order(1, { payment_in_progress: true, seconds_left: 50 }));
    expect(page.text('.stamp')).toBe('Confirmando pago');
    expect(page.element.querySelector('.sum .small')).toBeNull();
    expect(page.text('[aria-live=polite]')).toBe('');

    await page.settle(POLL_MS);
    // Con una lectura en curso no pide otra.
    await page.settle(POLL_MS);
    await page.read(order(1, PAID));
    await page.settle(POLL_MS);

    expect(page.pending('GET', `${ORDERS}/${idOf(1)}`)).toEqual([]);
    expect(page.text('.stamp')).toBe('Pagada, por despachar');
  });

  it('al volver a la pestaña relee la orden', async () => {
    const page = await setup();
    await page.show(order(1));
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
    document.dispatchEvent(new Event('visibilitychange'));
    expect(page.pending('GET', `${ORDERS}/${idOf(1)}`)).toEqual([]);

    hidden.mockReturnValue(false);
    document.dispatchEvent(new Event('visibilitychange'));
    await page.read(order(1, { seconds_left: 30 }));

    expect(page.text('.sum .small')).toBe('Quedan 0:30');
  });

  it('muestra los cambios en vivo, también en la lista', async () => {
    const page = await setup();
    await page.show(order(1, PAID));
    expect(page.follow).toHaveBeenCalledWith(idOf(1));

    await page.live({ type: 'event' });
    await page.read(order(1, SENT));

    expect(page.text('.stamp')).toBe('En despacho');
    expect(page.texts('.order of-badge')).toEqual(['En despacho']);
    expect(page.toasts()).toEqual(['Orden 11111111: En despacho']);
  });

  it('si los cambios no llegan en vivo lo dice y deja volver a conectar', async () => {
    const page = await setup();
    await page.show(order(1));
    await page.live({ type: 'unavailable', code: 'order_not_found' });
    await page.click('Volver a conectar');

    expect(page.follow).toHaveBeenCalledTimes(2);
    expect(page.find('Volver a conectar')).toBeUndefined();
    await page.live({ type: 'reload' });
    await page.read(order(1));
  });

  it.each([
    [404, 'No encontramos la orden'],
    [422, 'No encontramos la orden'],
    [0, 'No hay conexión con el servidor'],
  ])('si la orden responde %i lo dice y deja reintentar', async (status, message) => {
    const page = await setup({ url: `/ordenes/${idOf(9)}` });
    expect(page.element.querySelector('of-order-detail .skeleton')).not.toBeNull();
    await page.list([]);
    await page.fail('GET', `${ORDERS}/${idOf(9)}`, { status });
    expect(page.text('.missing p')).toBe(message);

    await page.click('Reintentar');
    await page.read(order(9));
    expect(page.text('#order-number')).toBe('99999999');

    document.dispatchEvent(new Event('visibilitychange'));
    await page.fail('GET', `${ORDERS}/${idOf(9)}`, { status: 0 });
    expect(page.text('.detail [role=alert] span')).toContain('los datos pueden ser antiguos');
    await page.click('Reintentar');
    await page.read(order(9));
    expect(page.element.querySelector('.detail [role=alert]')).toBeNull();
  });

  it('copia el número y la clave con que se creó', async () => {
    localStorage.setItem('orderflow.order-keys', JSON.stringify([[idOf(1), '1-2-3-4']]));
    const writeText = vi.fn((_text: string) => Promise.resolve());
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    const page = await setup();
    await page.show(order(1));

    await page.click('Copiar número');
    await page.click('Copiar clave');
    expect(writeText.mock.calls).toEqual([[idOf(1)], ['1-2-3-4']]);

    writeText.mockRejectedValue(new DOMException('no', 'NotAllowedError'));
    await page.click('Copiar clave');
    expect(page.toasts()).toEqual([
      'Número de orden copiado',
      'Idempotency-Key copiado',
      'Tu navegador no permite copiar. Selecciona el texto',
    ]);
  });
});

describe('acciones', () => {
  const LOST = { ...FAILED, delivery_failure_reason: 'LOST' };
  const RETURNED = { ...FAILED, status: 'RETURNED' };

  it.each<[string, Partial<OrderOut>, string, string, object | null, Partial<OrderOut>, string]>([
    [
      'Cancelar',
      PAID,
      'Vuelve al stock 1 unidad. Se solicitará el reembolso del pago.',
      'cancellation',
      { reason: 'CUSTOMER' },
      CANCELLED,
      'Orden cancelada: 1 unidad volvió al stock',
    ],
    [
      'Cancelar',
      { lines: [line('BOT', 3)] },
      'Vuelven al stock 3 unidades.',
      'cancellation',
      { reason: 'CUSTOMER' },
      { ...CANCELLED, lines: [line('BOT', 3)] },
      'Orden cancelada: 3 unidades volvieron al stock',
    ],
    [
      'Marcar entregada',
      SENT,
      'El plazo de retracto del cliente corre desde mañana.',
      'deliver',
      null,
      DELIVERED,
      'Listo: Entregada',
    ],
    [
      'Registrar entrega fallida',
      SENT,
      'Úsalo solo si el courier ya no hará más intentos.',
      'fail-delivery',
      { reason: 'UNREACHABLE' },
      FAILED,
      'Listo: No entregada',
    ],
    [
      'Registrar pérdida',
      FAILED,
      'El paquete se perdió en el viaje de vuelta. Se solicitará el reembolso.',
      'fail-delivery',
      { reason: 'LOST' },
      LOST,
      'Listo: No entregada',
    ],
    [
      'Recibir devolución',
      FAILED,
      'La orden se marcará como devuelta y sus unidades vuelven al stock. Se solicitará el reembolso.',
      'receive-return',
      null,
      RETURNED,
      'Listo: Devuelta',
    ],
    [
      'Recibir devolución',
      LOST,
      'La orden se marcará como devuelta y sus unidades vuelven al stock. El reembolso ya se solicitó.',
      'receive-return',
      null,
      RETURNED,
      'Listo: Devuelta',
    ],
    [
      'Retracto',
      DELIVERED,
      'Debes devolver el producto. El reembolso se solicita cuando la bodega lo reciba y lo revise.',
      'retract',
      null,
      { ...DELIVERED, status: 'RETURN_PENDING' },
      'Listo: Devolución en camino',
    ],
  ])('%s: %j', async (label, before, explained, path, body, after, toast) => {
    const page = await setup();
    await page.show(order(1, before));

    await page.click(label);
    expect(page.text('dialog h2')).toBe(label);
    expect(page.text('dialog p')).toBe(explained);
    await page.submit();
    expect(page.text('dialog [type=submit]')).toBe('Guardando…');
    await page.submit();

    expect(await page.reply('POST', `${ORDERS}/${idOf(1)}/${path}`, order(1, after))).toEqual(body);
    await page.read(order(1, after));
    expect(page.element.querySelector('dialog')).toBeNull();
    expect(page.toasts()).toEqual([toast]);
    // El botón que abrió el diálogo ya no está.
    expect(document.activeElement?.id).toBe('order-number');
  });

  it('la tienda elige quién cancela; un cliente no', async () => {
    const store = await setup();
    await store.show(order(1));
    await store.click('Cancelar');
    const reason = store.element.querySelector<HTMLSelectElement>('[name=reason]');
    if (reason) reason.value = 'STORE';
    await store.submit();
    expect(
      await store.reply('POST', `${ORDERS}/${idOf(1)}/cancellation`, order(1, CANCELLED)),
    ).toEqual({ reason: 'STORE' });
    TestBed.resetTestingModule();

    const customer = await setup({ without: ['orders:cancel'] });
    await customer.show(order(1));
    await customer.click('Cancelar');
    expect(customer.element.querySelector('[name=reason]')).toBeNull();
    await customer.submit();
    expect(
      await customer.reply('POST', `${ORDERS}/${idOf(1)}/cancellation`, order(1, CANCELLED)),
    ).toEqual({ reason: 'CUSTOMER' });
  });

  it.each([
    [null, 'INPUT'],
    [[], 'INPUT'],
    [['Starken', 'Chilexpress'], 'SELECT'],
  ])('despacha con los couriers de la tienda: %j', async (couriers, control) => {
    const page = await setup();
    if (couriers) {
      void TestBed.inject(Store).load();
      await page.reply('GET', 'https://orders.test/tenants/default', {
        policies: { locale: 'es-CL', timezone: 'America/Santiago', couriers },
      });
    }
    await page.show(order(1, PAID));

    await page.click('Despachar');
    const field = (name: string) =>
      page.element.querySelector<HTMLInputElement>(`dialog [name=${name}]`);
    const [courier, tracking] = [field('courier'), field('tracking')];
    if (!courier || !tracking) throw new Error('Faltan campos');
    expect(courier.tagName).toBe(control);
    courier.value = 'Starken';
    tracking.value = 'S-1';
    await page.submit();

    expect(await page.reply('POST', `${ORDERS}/${idOf(1)}/dispatch`, order(1, SENT))).toEqual({
      courier: 'Starken',
      tracking_number: 'S-1',
    });
  });

  it('un paquete perdido se reembolsa de inmediato', async () => {
    const page = await setup();
    await page.show(order(1, SENT));
    await page.click('Registrar entrega fallida');
    expect(page.text('dialog [role=status]')).toContain('cuando el paquete vuelva a la bodega');

    const reason = page.element.querySelector<HTMLSelectElement>('dialog select');
    if (reason) reason.value = 'LOST';
    reason?.dispatchEvent(new Event('change'));
    await page.settle();

    expect(page.text('dialog [role=status]')).toBe('Se solicitará el reembolso.');
  });

  it.each<[string, Partial<OrderOut>, string, string, string]>([
    [
      'Cancelar',
      PAID,
      'cancellation',
      'InvalidOrderTransitionError',
      'La orden cambió mientras la veías',
    ],
    [
      'Cancelar',
      {},
      'cancellation',
      'PaymentInProgressError',
      'Estamos confirmando un pago de esta orden. Espera unos segundos',
    ],
    [
      'Retracto',
      DELIVERED,
      'retract',
      'RetractPeriodExpiredError',
      'El plazo de retracto venció el 09-01-2027',
    ],
  ])('%s %j: si la orden cambió, avisa y la relee', async (label, before, path, error, toast) => {
    const page = await setup();
    await page.show(order(1, before));
    await page.click(label);
    await page.submit();
    await page.fail('POST', `${ORDERS}/${idOf(1)}/${path}`, { status: 409, error });
    await page.read(order(1, before));

    expect(page.element.querySelector('dialog')).toBeNull();
    expect(page.toasts()).toEqual([toast]);
    // El botón sigue ahí y recupera el foco.
    expect(document.activeElement?.id).not.toBe('order-number');
  });

  it.each<[Failure, string]>([
    [{ status: 0 }, 'No hay conexión con el servidor'],
    [
      { status: 422, error: 'InvalidRequestError', detail: 'interno' },
      'Revisa los datos ingresados',
    ],
    [{ status: 422, error: 'InvalidOrderError', detail: 'Falta el courier' }, 'Falta el courier'],
    [{ status: 422 }, 'No pudimos completar la operación. Intenta de nuevo en unos segundos.'],
  ])('un error deja el diálogo abierto y lo explica: %j', async (failure, message) => {
    const page = await setup();
    await page.show(order(1));
    await page.click('Cancelar');
    await page.submit();
    await page.fail('POST', `${ORDERS}/${idOf(1)}/cancellation`, failure);

    expect(page.text('dialog [role=alert]')).toBe(message);
    await page.click('Volver');
    expect(page.element.querySelector('dialog')).toBeNull();
  });

  it('si se cierra sin esperar, el resultado igual se avisa', async () => {
    const page = await setup();
    await page.show(order(1));
    await page.click('Cancelar');
    await page.submit();
    page.element.querySelector('dialog')?.dispatchEvent(new Event('close'));
    await page.settle();
    await page.fail('POST', `${ORDERS}/${idOf(1)}/cancellation`, { status: 0 });
    expect(page.toasts()).toEqual(['No hay conexión con el servidor']);

    await page.click('Cancelar');
    await page.submit();
    await page.click('Volver');
    await page.reply('POST', `${ORDERS}/${idOf(1)}/cancellation`, order(1, CANCELLED));
    expect(page.toasts()).toContain('Orden cancelada: 1 unidad volvió al stock');
  });

  it('el diálogo se cierra si la orden cambia y la acción ya no corresponde', async () => {
    const page = await setup();
    await page.show(order(1));
    await page.click('Cancelar');

    await page.live({ type: 'event' });
    await page.read(order(1, { seconds_left: 900 }));
    expect(page.element.querySelector('dialog')).not.toBeNull();
    await page.live({ type: 'event' });
    await page.read(order(1, CANCELLED));

    expect(page.element.querySelector('dialog')).toBeNull();
  });
});

describe('pago', () => {
  const START = `${ORDERS}/${idOf(1)}/payment-transactions`;
  const CONFIRM = `${ORDERS}/${idOf(1)}/payment`;
  const ANSWER = 'https://orders.test/simulated-webpay/payments';
  const TRANSACTION = {
    token: 't-1',
    amount: '10000.00',
    currency: 'CLP',
    url: '',
    expires_at: '',
  };
  const REJECTED: Partial<OrderOut> = { ...CANCELLED, cancel_reason: 'PAYMENT_REJECTED' };
  const UNKNOWN =
    'No sabemos si el pago anterior se completó. Revisa la orden antes de volver a pagar';
  const NOT_ANYMORE = { status: 409, error: 'InvalidOrderTransitionError' };

  async function open() {
    const page = await setup();
    await page.show(order(1));
    await page.click('Pagar');
    return page;
  }

  async function begun() {
    const page = await open();
    expect(page.text('dialog [role=status]')).toBe('Conectando con la pasarela…');
    await page.reply('POST', START, TRANSACTION);
    await page.read(order(1));
    expect(page.text('dialog strong')).toBe('$10.000');
    return page;
  }

  it.each<[string, boolean, string, Partial<OrderOut>, string]>([
    ['Aprobar pago', true, 'ACCEPTED', PAID, 'Pago aprobado'],
    ['Rechazar pago', false, 'REJECTED', REJECTED, 'Pago rechazado: la orden se canceló'],
  ])('%s', async (label, approve, result, after, toast) => {
    const page = await begun();

    await page.click(label);
    expect(page.text('dialog [role=status]')).toBe('Confirmando el pago…');
    await page.click(label); // Mientras se confirma, otro clic no hace nada.
    expect(await page.reply('POST', ANSWER, {})).toEqual({ token: 't-1', approve });
    const body = await page.reply('POST', CONFIRM, { order: order(1, after), result });
    await page.read(order(1, after));

    expect(body).toEqual({ token: 't-1' });
    expect(page.element.querySelector('dialog')).toBeNull();
    expect(page.toasts()).toEqual([toast]);
  });

  it('"Reintentar" repite el mismo paso, con la misma transacción', async () => {
    const page = await open();
    await page.fail('POST', START, { status: 503, error: 'PaymentGatewayUnavailableError' });
    expect(page.text('dialog [role=alert]')).toBe(
      'La pasarela no responde. Intenta de nuevo en unos segundos',
    );
    await page.click('Reintentar');
    await page.reply('POST', START, TRANSACTION);
    await page.click('Aprobar pago');
    await page.reply('POST', ANSWER, {});
    await page.fail('POST', CONFIRM, { status: 0 });
    // El pago puede haber quedado en curso: el diálogo espera el resultado.
    await page.read(order(1, { payment_in_progress: true }));
    expect(page.find('Aprobar pago')).toBeUndefined();

    await page.click('Reintentar');
    expect(await page.reply('POST', ANSWER, {})).toEqual({ token: 't-1', approve: true });
    await page.reply('POST', CONFIRM, { order: order(1, PAID), result: 'ACCEPTED' });

    expect(page.toasts()).toEqual(['Orden 11111111: Confirmando pago', 'Pago aprobado']);
  });

  it('un cobro que no calza no se reintenta', async () => {
    const page = await begun();
    await page.click('Aprobar pago');
    await page.reply('POST', ANSWER, {});
    await page.fail('POST', CONFIRM, { status: 502, error: 'PaymentMismatchError' });

    expect(page.text('dialog [role=alert]')).toContain('no vuelvas a pagar');
    expect(page.find('Reintentar')).toBeUndefined();
  });

  it.each<[string, Partial<OrderOut> | null, string]>([
    [
      'venció',
      { ...CANCELLED, cancel_reason: 'PAYMENT_EXPIRED' },
      'Se acabó el tiempo para pagar. No se te cobró nada',
    ],
    ['está por vencer', { seconds_left: 0 }, 'Se acabó el tiempo para pagar. No se te cobró nada'],
    ['la cancelaron', CANCELLED, 'La orden ya no se puede pagar. No se te cobró nada'],
    ['ya se pagó', PAID, 'Esta orden ya tenía un pago registrado'],
    [
      'se pagó y se canceló',
      { ...CANCELLED, payment_ref: 'WP-1' },
      'Esta orden ya tenía un pago registrado',
    ],
    ['otro pago está en curso', { payment_in_progress: true }, UNKNOWN],
    ['no se sabe', null, UNKNOWN],
  ])('si ya no se puede pagar dice por qué: %s', async (_, now, message) => {
    const page = await open();
    await page.fail('POST', START, NOT_ANYMORE);
    if (now) await page.read(order(1, now));
    else await page.fail('GET', `${ORDERS}/${idOf(1)}`, { status: 0 });

    expect(page.element.querySelector('dialog')).toBeNull();
    expect(page.toasts()).toEqual([message]);
  });

  it('con un pago en camino no se abre otra acción', async () => {
    const page = await begun();
    await page.click('Aprobar pago');
    await page.click('Volver');
    expect(page.button('Pagar').getAttribute('aria-disabled')).toBe('true');
    await page.click('Pagar');
    expect(page.element.querySelector('dialog')).toBeNull();
    expect(page.pending('POST', START)).toEqual([]);
  });

  it('si se cierra antes de elegir, un problema no interrumpe', async () => {
    const page = await open();
    await page.click('Volver');
    await page.fail('POST', START, { status: 0 });

    expect(page.toasts()).toEqual([]);
  });

  it.each<[Failure | null, string]>([
    [{ status: 0 }, 'No hay conexión con el servidor'],
    [null, 'Pago aprobado'],
  ])('si se cierra después de elegir, el resultado se avisa: %j', async (failure, toast) => {
    const page = await begun();
    await page.click('Aprobar pago');
    page.element.querySelector('dialog')?.dispatchEvent(new Event('close'));
    await page.settle();
    await page.reply('POST', ANSWER, {});
    if (failure) await page.fail('POST', CONFIRM, failure);
    else await page.reply('POST', CONFIRM, { order: order(1, PAID), result: 'ACCEPTED' });

    expect(page.toasts()).toEqual([toast]);
  });
});

it('una dirección con más partes no es de esta vista', async () => {
  TestBed.configureTestingModule({ providers: [provideRouter(routes)] });
  await expect(TestBed.inject(Router).navigateByUrl('/a/b')).rejects.toThrow('NG04002');
});
