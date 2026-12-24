import { Location } from '@angular/common';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { Component, DOCUMENT, ErrorHandler } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { Title } from '@angular/platform-browser';
import { Router, Routes } from '@angular/router';
import { ApiError } from '@orderflow/api';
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
  const logged = vi.spyOn(console, 'error').mockImplementation(() => undefined);
  const { providers } = appConfig(federation as unknown as Federation, {
    ordersUrl: 'https://orders.test',
    auditUrl: 'https://audit.test',
  });
  TestBed.configureTestingModule({
    providers: [providers, provideHttpClientTesting(), { provide: PAGE, useValue: { reload } }],
  });
  const http = TestBed.inject(HttpTestingController);
  const router = TestBed.inject(Router);
  const fixture = TestBed.createComponent(Shell);
  const element = fixture.nativeElement as HTMLElement;

  /** Espera a que termine la navegación en curso, respondiendo el manifiesto cuando se pida. */
  const settle = async (manifest: object) => {
    await vi.waitFor(() => {
      http.match('federation.manifest.json').forEach((request) => {
        request.flush(manifest);
      });
      expect(router.currentNavigation()).toBeNull();
    }, WAIT);
    await fixture.whenStable();
  };
  const press = (selector: string) => {
    element.querySelector<HTMLElement>(selector)?.click();
  };
  return {
    federation,
    reload,
    logged,
    settle,
    open: async (url: string, manifest: object = MANIFEST) => {
      void router.navigateByUrl(url);
      await settle(manifest);
    },
    press,
    pressAndSettle: async (selector: string) => {
      press(selector);
      await settle(MANIFEST);
    },
    heading: () => element.querySelector('main h1')?.textContent,
    current: () => element.querySelector('nav [aria-current="page"]')?.textContent.trim(),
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

  it('al volver atrás, "Reintentar" abre la vista de la barra y no la última que falló', async () => {
    const panel = setup();
    panel.federation.initRemoteEntry.mockRejectedValue(new Error('sin respuesta'));
    await panel.open('/carrito');
    await panel.open('/ordenes');
    expect(TestBed.inject(Location).path()).toBe('/ordenes');

    TestBed.inject(Location).back();
    await vi.waitFor(() => {
      expect(TestBed.inject(Location).path()).toBe('/carrito');
    }, WAIT);
    panel.federation.initRemoteEntry.mockResolvedValue(undefined);
    await panel.pressAndSettle('main button');

    expect(panel.heading()).toBe('mf-carrito');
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
