import { Location } from '@angular/common';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { Component, DOCUMENT, ErrorHandler, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { Title } from '@angular/platform-browser';
import { Route, Router, Routes } from '@angular/router';
import { ApiError, BrandOut, Permissions } from '@orderflow/api';
import { Live, LiveState } from '@orderflow/live';
import { of } from 'rxjs';
import { appConfig } from './app.config';
import { Federation, FEDERATION, REMOTE_TIMEOUT_MS, RemoteLoader } from './remote-loader';
import { Shell } from './shell';
import { PAGE } from './view-failure';

const MANIFEST = Object.fromEntries(
  ['mf-catalogo', 'mf-carrito', 'mf-ordenes', 'mf-auditoria'].map((name) => [
    name,
    `https://cdn.test/${name}/remoteEntry.json`,
  ]),
);

/** Tope holgado: solo se agota si la navegación no termina, no porque el equipo vaya lento. */
const WAIT = { timeout: 4_000 };

/** La conexión en vivo, con el estado que decida la prueba. */
function fakeLive() {
  return {
    state: signal<LiveState>('connected'),
    lastEventAt: signal<string | null>(null),
    start: vi.fn(),
    retryNow: vi.fn(),
  };
}

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal('matchMedia', () => Object.assign(new EventTarget(), { matches: false }));
});

afterEach(() => {
  vi.unstubAllGlobals();
});

/** Federación en memoria: cada remoto muestra su propio nombre. */
function fakeFederation() {
  const initRemoteEntry = vi.fn((_url: string, _name: string) => Promise.resolve());
  const loadRemoteModule = vi.fn((name: string): Promise<{ routes: Routes }> => {
    @Component({ template: `<h1>{{ name }}</h1>` })
    class RemotePage {
      readonly name = name;
    }
    return Promise.resolve({ routes: [{ path: '', component: RemotePage }] });
  });
  return { initRemoteEntry, loadRemoteModule };
}

function setup() {
  const federation = fakeFederation();
  const reload = vi.fn();
  const live = fakeLive();
  const logged = vi.spyOn(console, 'error').mockImplementation(() => undefined);
  const { providers } = appConfig(federation as unknown as Federation, {
    ordersUrl: 'https://orders.test',
    auditUrl: 'https://audit.test',
  });
  TestBed.configureTestingModule({
    providers: [
      providers,
      provideHttpClientTesting(),
      { provide: PAGE, useValue: { reload } },
      { provide: Live, useValue: live },
    ],
  });
  const http = TestBed.inject(HttpTestingController);
  const router = TestBed.inject(Router);
  // En la aplicación lo activa el arranque: sin esto, el router no se entera de "atrás".
  router.setUpLocationChangeListener();
  const fixture = TestBed.createComponent(Shell);
  const element = fixture.nativeElement as HTMLElement;

  /** Espera a que termine la navegación en curso, respondiendo el manifiesto cuando se pida. */
  const settle = async (manifest: object, arrived: () => void = () => undefined) => {
    await vi.waitFor(() => {
      http.match('federation.manifest.json').forEach((request) => {
        request.flush(manifest);
      });
      expect(router.currentNavigation()).toBeNull();
      arrived();
    }, WAIT);
    await fixture.whenStable();
  };
  const press = (selector: string) => {
    element.querySelector<HTMLElement>(selector)?.click();
  };
  return {
    element,
    http,
    live,
    stable: () => fixture.whenStable(),
    federation,
    reload,
    logged,
    settle,
    open: async (url: string, manifest: object = MANIFEST) => {
      void router.navigateByUrl(url);
      await settle(manifest);
    },
    press,
    back: async (expected: string) => {
      TestBed.inject(Location).back();
      // El router empieza a navegar un instante después de que cambia la dirección.
      await settle(MANIFEST, () => {
        expect(router.url).toBe(expected);
      });
    },
    pressAndSettle: async (selector: string) => {
      press(selector);
      await settle(MANIFEST);
    },
    heading: () => element.querySelector('main h1')?.textContent,
    current: () => element.querySelector('header [aria-current="page"]')?.textContent.trim(),
    toasts: async () => {
      await fixture.whenStable();
      return [...element.querySelectorAll('of-toast-outlet p')].map((toast) => toast.textContent);
    },
  };
}

describe('panel', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it.each([
    ['/', 'mf-catalogo', 'Catálogo y stock', 'Catálogo y stock · OrderFlow'],
    ['/carrito', 'mf-carrito', 'Carrito', 'Carrito · OrderFlow'],
    ['/ordenes', 'mf-ordenes', 'Órdenes', 'Órdenes · OrderFlow'],
    ['/auditoria', 'mf-auditoria', 'Auditoría', 'Auditoría · OrderFlow'],
    ['/ordenes/7f3a/auditoria', 'mf-auditoria', 'Órdenes', 'Auditoría · OrderFlow'],
  ])('%s carga solo %s', async (url, remote, link, title) => {
    const panel = setup();

    await panel.open(url);

    expect(panel.heading()).toBe(remote);
    expect(panel.current()).toBe(link);
    expect(TestBed.inject(Title).getTitle()).toBe(title);
    expect(panel.federation.initRemoteEntry.mock.calls).toEqual([[MANIFEST[remote], remote]]);
    expect(panel.federation.loadRemoteModule.mock.calls).toEqual([[remote, './routes']]);
  });

  it('una dirección desconocida ofrece volver al catálogo', async () => {
    const panel = setup();

    await panel.open('/no-existe');
    expect(panel.heading()).toBe('No encontramos esta página');

    await panel.pressAndSettle('main button');
    expect(panel.heading()).toBe('mf-catalogo');
  });
});

describe('barra superior', () => {
  const PUERTO = {
    display_name: 'Tienda Puerto',
    scheme: 'dark',
    colors: { primary: '#F2B705', on_primary: '#1A1A1A' },
    icons: { logo: '/puerto.svg', favicon: '/puerto.png' },
  } as BrandOut;

  async function openWith(brand: BrandOut) {
    const panel = setup();
    await panel.open('/catalogo');
    panel.http.expectOne('https://audit.test/tenants/default/brand').flush(brand);
    panel.http
      .expectOne('https://orders.test/tenants/default')
      .flush({ currency: 'CLP', policies: { locale: 'es-CL', timezone: 'UTC' } });
    await vi.waitFor(async () => {
      await panel.stable();
      expect(panel.element.querySelector('.brand img')).not.toBeNull();
    }, WAIT);
    return panel;
  }
  const text = (element: Element | null) => element?.textContent.replace(/\s+/g, ' ').trim();

  afterEach(() => {
    vi.restoreAllMocks();
    document.documentElement.removeAttribute('style');
    document.querySelector('link[rel="icon"]')?.remove();
  });

  it('muestra OrderFlow hasta tener la marca, y después la de la tienda', async () => {
    const icon = document.createElement('link');
    icon.rel = 'icon';
    document.head.append(icon);
    const waiting = setup();
    await waiting.open('/catalogo');
    expect(text(waiting.element.querySelector('.brand'))).toBe('OrderFlow');
    TestBed.resetTestingModule();

    const { element } = await openWith(PUERTO);

    const logo = element.querySelector<HTMLImageElement>('.brand img');
    expect(logo?.getAttribute('src')).toBe('/puerto.svg');
    expect(logo?.alt).toBe('Logo de Tienda Puerto');
    expect(text(element.querySelector('.brand span'))).toBe('Tienda Puerto CLP');
    expect(icon.getAttribute('href')).toBe('/puerto.png');
    expect(document.documentElement.dataset['scheme']).toBe('dark');
  });

  it('el modo se elige en "Mis datos", dentro de "Mi cuenta"', async () => {
    const panel = await openWith({ ...PUERTO, scheme: 'light' });
    const menu = () => panel.element.querySelector('#account-menu');
    const toggle = panel.element.querySelector<HTMLElement>('[aria-controls="account-menu"]');
    expect(menu()).toBeNull();

    toggle?.click();
    await panel.stable();
    expect(toggle?.getAttribute('aria-expanded')).toBe('true');
    expect(text(menu()?.querySelector('h2') ?? null)).toBe('Mis datos');

    [...(menu()?.querySelectorAll('button') ?? [])].at(-1)?.click();
    await panel.stable();
    expect(document.documentElement.dataset['scheme']).toBe('dark');
    expect(menu()).not.toBeNull();
  });

  it.each([
    ['un clic fuera', () => new MouseEvent('click', { bubbles: true })],
    ['Escape', () => new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })],
  ])('la cuenta se cierra con %s', async (_, event) => {
    const panel = setup();
    await panel.open('/catalogo');
    panel.press('[aria-controls="account-menu"]');
    await panel.stable();
    expect(panel.element.querySelector('#account-menu')).not.toBeNull();

    document.body.dispatchEvent(event());
    await panel.stable();

    expect(panel.element.querySelector('#account-menu')).toBeNull();
  });

  it('Escape dentro de la cuenta devuelve el foco a su botón', async () => {
    const panel = setup();
    document.body.append(panel.element);
    await panel.open('/catalogo');
    const toggle = panel.element.querySelector<HTMLElement>('[aria-controls="account-menu"]');
    toggle?.click();
    await panel.stable();
    const option = panel.element.querySelector<HTMLElement>('#account-menu button');
    option?.focus();
    expect(document.activeElement).toBe(option);

    option?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    await panel.stable();

    expect(panel.element.querySelector('#account-menu')).toBeNull();
    expect(document.activeElement).toBe(toggle);
  });

  it('busca en el catálogo desde cualquier vista, con la búsqueda en la dirección', async () => {
    const panel = setup();
    await panel.open('/ordenes');
    const input = panel.element.querySelector<HTMLInputElement>('[role="search"] input');
    if (!input) throw new Error('No hay búsqueda');
    const router = TestBed.inject(Router);
    const go = async (text: string, event: 'submit' | 'input', url: string) => {
      input.value = text;
      const target = event === 'submit' ? input.form : input;
      const sent = new Event(event, { cancelable: true });
      target?.dispatchEvent(sent);
      expect(sent.defaultPrevented).toBe(event === 'submit');
      await panel.settle(MANIFEST, () => {
        expect(router.url).toBe(url);
      });
    };

    await go('', 'input', '/ordenes');
    await go('bota', 'input', '/ordenes');
    await go(' botas ', 'submit', '/catalogo?q=botas');
    expect(panel.heading()).toBe('mf-catalogo');
    expect(input.value).toBe('botas');

    await go('bota', 'input', '/catalogo?q=botas');
    await go('', 'input', '/catalogo');

    await go('termo', 'submit', '/catalogo?q=termo');
    await panel.back('/catalogo');
    expect(input.value).toBe('');
  });

  it.each([
    ['7F3a1b2c-0000-4000-8000-0000000000aA', true, '/ordenes/7f3a1b2c-0000-4000-8000-0000000000aa'],
    ['7f3a1b2c0000400080000000000000Aa', true, '/ordenes/7f3a1b2c-0000-4000-8000-0000000000aa'],
    ['7f3a1b2c0000400080000000000000aa', false, '/catalogo?q=7f3a1b2c0000400080000000000000aa'],
  ])(
    'buscar el número de orden %s la abre si puede ver órdenes: %s',
    async (number, allowed, url) => {
      const panel = setup();
      vi.spyOn(TestBed.inject(Permissions), 'can').mockImplementation(
        (permission) => allowed || permission === 'catalog:read',
      );
      await panel.open('/catalogo');
      const input = panel.element.querySelector<HTMLInputElement>('[role="search"] input');
      if (!input) throw new Error('No hay búsqueda');

      input.value = ` ${number} `;
      input.form?.dispatchEvent(new Event('submit', { cancelable: true }));
      await panel.settle(MANIFEST, () => {
        expect(TestBed.inject(Router).url).toBe(url);
      });
    },
  );

  it('"Mi cuenta" lleva a las órdenes activas y a las pasadas, y se cierra', async () => {
    const panel = setup();
    await panel.open('/catalogo');
    for (const [position, url] of [
      [
        0,
        '/ordenes?estado=PENDING_PAYMENT&estado=AWAITING_DISPATCH&estado=IN_DISPATCH&estado=DELIVERY_FAILED&estado=RETURN_PENDING',
      ],
      [1, '/ordenes?estado=DELIVERED&estado=RETURNED&estado=CANCELLED'],
    ] as const) {
      panel.press('[aria-controls="account-menu"]');
      await panel.stable();
      panel.element.querySelectorAll<HTMLElement>('#account-menu a')[position]?.click();
      await panel.settle(MANIFEST, () => {
        expect(TestBed.inject(Router).url).toBe(url);
      });
      expect(panel.element.querySelector('#account-menu')).toBeNull();
    }
  });

  it('sin permisos no muestra las secciones ni el carrito, y no lo lee', async () => {
    localStorage.setItem('orderflow.cart', JSON.stringify({ cart_id: 'c-1', items: [] }));
    vi.spyOn(Permissions.prototype, 'can').mockReturnValue(false);
    const panel = setup();

    await panel.open('/catalogo');

    expect(panel.element.querySelectorAll('nav a')).toHaveLength(0);
    expect(panel.element.querySelector('a[href="/carrito"]')).toBeNull();
    panel.http.expectNone('https://orders.test/carts/c-1');
    expect(panel.element.querySelector('[role="search"]')).toBeNull();
    panel.press('[aria-controls="account-menu"]');
    await panel.stable();
    expect(panel.element.querySelector('#account-menu a')).toBeNull();
  });

  it('cuenta las unidades del carrito guardado', async () => {
    const items = [{ sku: 'POL', quantity: 1 }];
    localStorage.setItem('orderflow.cart', JSON.stringify({ cart_id: 'c-1', items }));
    const panel = setup();
    await panel.open('/catalogo');
    const link = () => text(panel.element.querySelector('a[href="/carrito"]'));
    const answer = async (quantity: number) => {
      const read = await vi.waitFor(() => panel.http.expectOne('https://orders.test/carts/c-1'));
      read.flush({ cart_id: 'c-1', items: [{ sku: 'POL', quantity }], order_id: null });
      await panel.stable();
    };
    expect(link()).toBe('Carrito');

    await answer(1);
    await vi.waitFor(() => {
      expect(link()).toBe('Carrito 1 unidad');
    });

    // Otra pestaña lo cambió.
    window.dispatchEvent(new StorageEvent('storage', { key: 'orderflow.cart' }));
    await answer(3);
    await vi.waitFor(() => {
      expect(link()).toBe('Carrito 3 unidades');
    });
  });

  it('dice el estado real de la conexión en vivo y la hora del último cambio', async () => {
    const panel = setup();
    await panel.open('/catalogo');
    const live = () => text(panel.element.querySelector('.live'));
    expect(panel.live.start).toHaveBeenCalledOnce();
    expect(live()).toBe('En vivo sin cambios aún');

    panel.live.lastEventAt.set('2026-12-28T12:05:00Z');
    panel.live.state.set('reconnecting');
    await panel.stable();
    expect(live()).toBe('Reconectando… último 09:05');
    expect(panel.element.querySelector('main .notice')).toBeNull();
  });

  it('sin conexión avisa que los datos pueden ser antiguos y deja reintentar', async () => {
    const panel = setup();
    await panel.open('/catalogo');
    panel.live.state.set('offline');
    await panel.stable();

    expect(text(panel.element.querySelector('main .notice span'))).toBe(
      'No recibimos cambios en vivo. Los datos pueden estar desactualizados.',
    );
    panel.press('main .notice button');
    panel.press('.live');
    expect(panel.live.retryNow).toHaveBeenCalledTimes(2);
  });
});

describe('remoto que no carga', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('muestra el error, deja usar las demás vistas y se recupera con "Reintentar"', async () => {
    const panel = setup();
    const down = new Error('sin respuesta');
    panel.federation.initRemoteEntry.mockRejectedValueOnce(down);

    await panel.open('/carrito');
    expect(panel.heading()).toBe('No pudimos abrir esta vista');
    expect(TestBed.inject(Router).url).toBe('/error-de-vista');
    expect(panel.logged.mock.lastCall?.[0]).toMatchObject({
      name: 'RemoteUnreachableError',
      message: 'No se pudo contactar a mf-carrito',
      cause: down,
    });

    await panel.pressAndSettle('main button');
    expect(panel.heading()).toBe('mf-carrito');
    expect(panel.reload).not.toHaveBeenCalled();

    await panel.open('/ordenes');
    expect(panel.heading()).toBe('mf-ordenes');
  });

  it('avisa si el manifiesto del entorno no lo incluye', async () => {
    const panel = setup();

    await panel.open('/carrito', {});

    expect(panel.heading()).toBe('No pudimos abrir esta vista');
    expect(panel.logged.mock.lastCall?.[0]).toMatchObject({
      cause: { message: 'federation.manifest.json no incluye mf-carrito' },
    });
  });

  it('recarga la página si falló la descarga de su código', async () => {
    const panel = setup();
    panel.federation.loadRemoteModule.mockRejectedValueOnce(new TypeError('Failed to fetch'));

    await panel.open('/carrito');
    panel.press('main button');

    expect(panel.reload).toHaveBeenCalledOnce();
  });

  it('la página que se recarga es la del navegador', () => {
    expect(TestBed.inject(PAGE)).toBe(TestBed.inject(DOCUMENT).location);
  });

  it.each([
    ['/carrito', 'mf-carrito'],
    ['/error-de-vista', 'mf-catalogo'],
  ])('al recargar la página de error con %s en la barra abre %s', async (inTheBar, remote) => {
    const panel = setup();
    TestBed.inject(Location).go(inTheBar);

    await panel.open('/error-de-vista');

    expect(panel.heading()).toBe(remote);
  });

  it('al volver atrás intenta abrir la vista de nuevo, sin mostrar el error anterior', async () => {
    const panel = setup();
    panel.federation.initRemoteEntry.mockRejectedValue(new Error('sin respuesta'));
    await panel.open('/carrito');
    await panel.open('/ordenes');
    expect(panel.heading()).toBe('No pudimos abrir esta vista');
    expect(TestBed.inject(Location).path()).toBe('/ordenes');
    panel.federation.initRemoteEntry.mockResolvedValue(undefined);
    await panel.open('/auditoria');

    await panel.back('/ordenes');
    expect(panel.heading()).toBe('mf-ordenes');

    await panel.back('/carrito');
    expect(panel.heading()).toBe('mf-carrito');
  });

  it('"Reintentar" conserva la dirección completa', async () => {
    const panel = setup();
    panel.federation.initRemoteEntry.mockRejectedValueOnce(new Error('sin respuesta'));
    await panel.open('/carrito?origen=correo#total');

    await panel.pressAndSettle('main button');

    expect(TestBed.inject(Router).url).toBe('/carrito?origen=correo#total');
  });

  it.each([
    ['initRemoteEntry', 'RemoteUnreachableError'],
    ['loadRemoteModule', 'TimeoutError'],
  ] as const)('deja de esperar si %s no responde', async (step, errorName) => {
    vi.useFakeTimers();
    try {
      const federation = fakeFederation();
      federation[step].mockReturnValue(new Promise<never>(() => undefined));
      TestBed.configureTestingModule({
        providers: [
          appConfig(federation as unknown as Federation, { ordersUrl: '', auditUrl: '' }).providers,
          provideHttpClientTesting(),
        ],
      });
      expect(TestBed.inject(FEDERATION)).toBe(federation);
      const outcome = TestBed.inject(RemoteLoader)
        .routes('mf-carrito')
        .catch((error: unknown) => error);
      TestBed.inject(HttpTestingController).expectOne('federation.manifest.json').flush(MANIFEST);

      await vi.advanceTimersByTimeAsync(REMOTE_TIMEOUT_MS);

      expect(await outcome).toMatchObject({ name: errorName });
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('código que el remoto descarga al abrir sus rutas', () => {
  @Component({ template: '' })
  class Page {}
  const never = new Promise<never>(() => undefined);

  async function routesOf(routes: Routes) {
    const federation = fakeFederation();
    federation.loadRemoteModule.mockResolvedValue({ routes });
    TestBed.configureTestingModule({
      providers: [
        appConfig(federation as unknown as Federation, { ordersUrl: '', auditUrl: '' }).providers,
        provideHttpClientTesting(),
      ],
    });
    const loaded = TestBed.inject(RemoteLoader).routes('mf-carrito');
    TestBed.inject(HttpTestingController).expectOne('federation.manifest.json').flush(MANIFEST);
    return loaded;
  }

  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it.each([
    ['loadComponent', { path: '', loadComponent: () => never }],
    ['loadChildren', { path: '', loadChildren: () => never }],
  ])('%s también deja de esperar', async (load, route: Route) => {
    const [parent] = await routesOf([{ path: '', children: [route] }]);
    const limited = parent?.children?.[0]?.[load as 'loadComponent' | 'loadChildren'];

    const outcome = Promise.resolve(limited?.()).catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(REMOTE_TIMEOUT_MS);

    expect(await outcome).toMatchObject({ name: 'TimeoutError' });
  });

  const later: Routes = [{ path: '', loadComponent: () => never }];
  it.each([
    ['como lista', () => of(later)],
    ['como export default', () => Promise.resolve({ default: later })],
  ])('el límite alcanza a las rutas que se descargan después, %s', async (_, loadChildren) => {
    const [parent] = await routesOf([{ path: '', loadChildren }]);
    const [child] = (await parent?.loadChildren?.()) as Routes;

    const outcome = Promise.resolve(child?.loadComponent?.()).catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(REMOTE_TIMEOUT_MS);

    expect(await outcome).toMatchObject({ name: 'TimeoutError' });
  });

  it('entrega sin cambios lo que no es una lista de rutas', async () => {
    const [parent] = await routesOf([
      { path: '', loadChildren: () => Page, loadComponent: () => Page },
    ]);

    expect(await parent?.loadChildren?.()).toBe(Page);
    expect(await parent?.loadComponent?.()).toBe(Page);
  });
});

describe('error que nadie capturó', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it.each([
    [new TypeError('x'), 'Algo falló en esta vista. El resto del panel sigue funcionando.'],
    [new ApiError(0, null, null, null), 'No hay conexión con el servidor'],
  ])('lo registra y avisa sin cerrar la vista: %s', async (error, message) => {
    const panel = setup();
    await panel.open('/catalogo');

    TestBed.inject(ErrorHandler).handleError(error);

    expect(panel.logged).toHaveBeenCalledWith(error);
    expect(await panel.toasts()).toEqual([message]);
    expect(panel.heading()).toBe('mf-catalogo');
  });
});
