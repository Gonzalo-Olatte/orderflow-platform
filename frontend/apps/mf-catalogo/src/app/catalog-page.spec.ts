import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { provideRouter, Router } from '@angular/router';
import { RouterTestingHarness } from '@angular/router/testing';
import {
  CartOut,
  CartStore,
  CatalogPage,
  Permission,
  Permissions,
  ProductOut,
  provideApi,
  Store,
} from '@orderflow/api';
import { EventUpdate, Live } from '@orderflow/live';
import { Toasts } from '@orderflow/ui';
import { Subject } from 'rxjs';
import { HIGHLIGHT_MS } from './catalog-data';
import { CatalogPage as CatalogPageComponent } from './catalog-page';
import { routes } from './routes';

const PRODUCTS = 'https://orders.test/products';
const DETAILS = 'https://audit.test/catalog/products?limit=100';

function product(sku: string, name: string, price: string, on_hand: number, reserved = 0) {
  return { sku, name, price, currency: 'CLP', on_hand, reserved, available: on_hand - reserved };
}

const JACKET = product('AND-CHA-001', 'Chaqueta cortaviento', '89990.00', 5, 2);
const BOOTS = product('AND-BOT-014', 'Botas de trekking', '129990.00', 30, 1);
const PACK = product('AND-MOC-207', 'Mochila de montaña', '54990.00', 4, 4);
const MUG = product('AND-TAZ-018', 'Tazón enlozado', '9990.00', 40);
const CATALOG = [JACKET, BOOTS, PACK, MUG];

const IMAGE = { url: '/fotos/chaqueta.webp', alt: 'Chaqueta azul con capucha' };
const DETAILS_PAGE: CatalogPage = {
  products: [
    {
      sku: JACKET.sku,
      image: IMAGE,
      attributes: {
        categoria: 'Ropa',
        descripcion: 'Corta el viento.',
        marca: 'Ruta Sur',
        material: 'Nylon',
        tallas: ['M', 'L'],
      },
    },
    {
      sku: BOOTS.sku,
      image: null,
      attributes: {
        categoria: 'Calzado',
        constructor: 'A mano',
        impermeable: true,
        marca: ['Nevado', 'Sur'],
        peso_kg: 1.5,
        vegano: false,
      },
    },
    { sku: PACK.sku, image: null, attributes: { categoria: 'Ropa', marca: 'Nevado' } },
  ],
  next_after: null,
};

let showModal: PropertyDescriptor | undefined;

beforeEach(() => {
  localStorage.clear();
  // jsdom no implementa showModal.
  showModal = Object.getOwnPropertyDescriptor(HTMLDialogElement.prototype, 'showModal');
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
});

afterEach(() => {
  if (showModal) Object.defineProperty(HTMLDialogElement.prototype, 'showModal', showModal);
  else Reflect.deleteProperty(HTMLDialogElement.prototype, 'showModal');
  vi.useRealTimers();
  vi.restoreAllMocks();
});

interface Options {
  readonly url?: string;
  readonly without?: readonly Permission[];
}

async function setup({ url = '/', without = [] }: Options = {}) {
  const updates: Subject<EventUpdate>[] = [];
  const stock = vi.fn(() => {
    const channel = new Subject<EventUpdate>();
    updates.push(channel);
    return channel;
  });
  TestBed.configureTestingModule({
    providers: [
      provideRouter(routes),
      provideApi({ ordersUrl: 'https://orders.test', auditUrl: 'https://audit.test' }),
      provideHttpClientTesting(),
      { provide: Live, useValue: { stock } },
    ],
  });
  vi.spyOn(TestBed.inject(Permissions), 'can').mockImplementation(
    (permission) => !without.includes(permission),
  );
  const http = TestBed.inject(HttpTestingController);
  const harness = await RouterTestingHarness.create(url);
  const element = harness.fixture.nativeElement as HTMLElement;
  const stable = async () => {
    // Con el reloj detenido Angular no llega a programar el dibujo: se le pide.
    if (vi.isFakeTimers()) harness.detectChanges();
    else await harness.fixture.whenStable();
  };
  const all = (selector: string) => [...element.querySelectorAll<HTMLElement>(selector)];
  const text = (node: Element | null | undefined) => node?.textContent.replace(/\s+/g, ' ').trim();
  const button = (label: string, within: ParentNode = element) => {
    const found = [...within.querySelectorAll('button')].find((one) => text(one) === label);
    if (!found) throw new Error(`No hay un botón "${label}"`);
    return found;
  };
  const card = (sku: string) => {
    const found = all('of-product-card').find(
      (one) => text(one.querySelector('of-barcode')) === sku,
    );
    if (!found) throw new Error(`No hay una tarjeta de ${sku}`);
    return found;
  };
  return {
    http,
    element,
    stable,
    all,
    button,
    card,
    stock,
    text: (selector: string) => text(element.querySelector(selector)),
    texts: (selector: string, within: ParentNode = element) =>
      [...within.querySelectorAll(selector)].map((one) => text(one)),
    names: () => all('of-product-card h2').map((one) => text(one)),
    click: async (label: string, within?: ParentNode) => {
      button(label, within).click();
      await stable();
    },
    answer: async (products: readonly ProductOut[] = CATALOG, details: object = DETAILS_PAGE) => {
      http.expectOne(PRODUCTS).flush(products);
      http.expectOne(DETAILS).flush(details);
      await stable();
    },
    send: async (update: EventUpdate) => {
      updates.at(-1)?.next(update);
      await stable();
    },
    type: async (selector: string, value: string) => {
      const input = element.querySelector<HTMLInputElement>(selector);
      if (!input) throw new Error(`No hay ${selector}`);
      input.value = value;
      input.dispatchEvent(new Event('input'));
      await stable();
    },
    leave: () => {
      harness.fixture.destroy();
    },
  };
}

type Page = Awaited<ReturnType<typeof setup>>;

function moved(sku: string, on_hand: number, reserved: number): EventUpdate {
  return stockEvent(sku, { on_hand, reserved, available: on_hand - reserved, quantity: 1 });
}

function repriced(sku: string, new_price: string, position: number | null = 1): EventUpdate {
  const payload = { old_price: '1', old_currency: 'CLP', new_price, new_currency: 'CLP' };
  return productEvent('ProductPriceChanged', sku, payload, position);
}

function stockEvent(sku: string, payload: Record<string, unknown>): EventUpdate {
  return productEvent('StockReserved', sku, payload, 1);
}

function productEvent(
  event_type: string,
  sku: string,
  payload: Record<string, unknown>,
  position: number | null,
): EventUpdate {
  return {
    type: 'event',
    channel: 'stock',
    order_id: null,
    event: {
      event_id: 'e1',
      event_type,
      event_version: 1,
      aggregate_id: sku,
      position,
      occurred_at: '2026-12-30T12:00:00Z',
      correlation_id: null,
      payload,
    },
  };
}

const count = (page: Page, sku: string) =>
  page.card(sku).querySelector('.count')?.textContent.replace(/\s+/g, ' ').trim();

describe('catálogo', () => {
  it('muestra cada producto con precio, stock, estado, foto y atributos, ordenados por SKU', async () => {
    const page = await setup();
    expect(page.element.querySelector('[aria-label="Cargando los productos"]')).not.toBeNull();

    await page.answer();

    expect(page.names()).toEqual([BOOTS.name, JACKET.name, PACK.name, MUG.name]);
    const jacket = page.card(JACKET.sku);
    expect(page.texts('.price', jacket)).toEqual(['$89.990']);
    expect(count(page, JACKET.sku)).toBe('3 libres, 2 apartadas');
    expect(page.texts('of-badge', jacket)).toEqual(['Pocas unidades']);
    expect(page.texts('li', jacket)).toEqual(['Material: Nylon', 'Tallas: M, L']);
    expect(jacket.querySelector('img')?.alt).toBe(IMAGE.alt);
    expect(page.texts('li', page.card(BOOTS.sku))).toEqual([
      'Constructor: A mano',
      'Impermeable: Sí',
      '+3',
    ]);
    expect(count(page, BOOTS.sku)).toBe('29 libres, 1 apartada');
    expect(page.texts('of-badge', page.card(PACK.sku))).toEqual(['Sin stock']);
    expect(page.texts('li', page.card(PACK.sku))).toEqual([]);
    expect(page.texts('of-badge', page.card(MUG.sku))).toEqual(['Con stock']);
    expect(page.texts('li', page.card(MUG.sku))).toEqual(['Sin atributos']);
  });

  it('resume la bodega y dice qué reponer primero', async () => {
    const page = await setup();
    await page.answer();

    expect(page.texts('.manifest strong')).toEqual(['72', '7', '1', '1']);
    expect(page.text('.manifest .first b')).toBe(PACK.name);

    await page.click('Ajustar stock', page.element.querySelector('.manifest') ?? undefined);
    expect(page.text('dialog h2')).toBe(`Ajustar stock de ${PACK.name}`);
  });

  it('usa el umbral de "pocas unidades" de la tienda, y sin nada que reponer no lo muestra', async () => {
    const page = await setup();
    const store = TestBed.inject(Store);
    void store.load();
    page.http.expectOne('https://orders.test/tenants/default').flush({
      currency: 'CLP',
      policies: { locale: 'es-CL', low_stock_threshold: 1 },
    });

    await page.answer([JACKET]);

    expect(page.texts('of-badge')).toEqual(['Con stock']);
    expect(page.element.querySelector('.first')).toBeNull();
  });

  it('pide todas las páginas de atributos', async () => {
    const page = await setup();
    page.http.expectOne(PRODUCTS).flush(CATALOG);
    const [first, ...rest] = DETAILS_PAGE.products;
    page.http.expectOne(DETAILS).flush({ products: [first], next_after: JACKET.sku });
    page.http
      .expectOne(({ params }) => params.get('after') === JACKET.sku)
      .flush({ products: rest, next_after: null });
    await page.stable();

    expect(page.texts('li', page.card(JACKET.sku))).toContain('Material: Nylon');
    expect(page.texts('li', page.card(BOOTS.sku))).toContain('Impermeable: Sí');
  });

  it('sin productos lo dice con la ilustración de la tienda', async () => {
    const page = await setup();
    await page.answer([]);

    expect(page.text('of-state-message')).toContain('Todavía no hay productos en el catálogo');
    const image = () => page.element.querySelector('of-state-message img')?.getAttribute('src');
    expect(image()).toBe('/assets/brand/empty-catalog.svg');

    void TestBed.inject(Store).load();
    page.http.expectOne('https://audit.test/tenants/default/brand').flush({
      colors: {},
      images: { empty_catalog: '/tienda/vacio.svg' },
    });
    await vi.waitFor(async () => {
      await page.stable();
      expect(image()).toBe('/tienda/vacio.svg');
    });

    await page.click('Actualizar');
    await page.answer([MUG]);
    expect(page.names()).toEqual([MUG.name]);
  });
});

describe('fallas de las APIs', () => {
  it('sin orders-inventory muestra el error y "Reintentar" vuelve a leer', async () => {
    const page = await setup();
    page.http.expectOne(PRODUCTS).error(new ProgressEvent('error'));
    await page.stable();

    expect(page.text('of-state-message p')).toBe('No hay conexión con el servidor');
    expect(page.element.querySelector('of-state-message img')?.getAttribute('src')).toBe(
      '/assets/brand/error.svg',
    );
    void TestBed.inject(Store).load();
    page.http.expectOne('https://audit.test/tenants/default/brand').flush({
      colors: {},
      images: { error: '/tienda/error.svg' },
    });
    await vi.waitFor(async () => {
      await page.stable();
      expect(page.element.querySelector('of-state-message img')?.getAttribute('src')).toBe(
        '/tienda/error.svg',
      );
    });

    await page.click('Reintentar');
    expect(page.element.querySelector('of-state-message')).toBeNull();
    // La lectura anterior de los atributos quedó cancelada: solo cuenta la nueva.
    const reads = page.http.match(({ urlWithParams }) => urlWithParams === DETAILS);
    expect(reads.map(({ cancelled }) => cancelled)).toEqual([true, false]);
    page.http.expectOne(PRODUCTS).flush(CATALOG);
    await page.stable();
    expect(page.names()).toHaveLength(4);
  });

  it('con el catálogo vacío, una falla al actualizar también se ve', async () => {
    const page = await setup();
    await page.answer([]);

    await page.click('Actualizar');
    page.http.expectOne(PRODUCTS).flush({}, { status: 500, statusText: 'Error' });
    await page.stable();

    expect(page.text('of-state-message p')).toMatch(/^No pudimos completar la operación/);
    expect(page.text('[aria-live]')).toMatch(/^No pudimos completar la operación/);
    expect(page.element.querySelector('of-state-message button')?.textContent).toBe('Reintentar');
  });

  it('si falla al actualizar conserva los productos y avisa que pueden ser antiguos', async () => {
    const page = await setup();
    await page.answer();

    await page.send({ type: 'reload' });
    page.http.expectOne(PRODUCTS).flush({}, { status: 500, statusText: 'Error' });
    await page.stable();

    expect(page.names()).toHaveLength(4);
    const notice = page.element.querySelector('.notice.bad') ?? undefined;
    expect(notice?.textContent).toContain('los datos pueden ser antiguos');
    // El aviso aparece dentro de una zona que ya existía, para que se anuncie.
    expect(notice?.parentElement?.getAttribute('role')).toBe('status');
    page.button('Reintentar', notice).focus();
    await page.click('Reintentar', notice);
    // El botón ya no existe: el foco sigue en la vista.
    expect(document.activeElement).toBe(page.element.querySelector('h1'));
    page.http.expectOne(PRODUCTS).flush(CATALOG);
    await page.stable();
    expect(page.element.querySelector('.notice')).toBeNull();
  });

  it('sin audit-catalog el precio y el stock siguen, y "Reintentar" trae los atributos', async () => {
    const page = await setup();
    page.http.expectOne(PRODUCTS).flush(CATALOG);
    await page.stable();
    expect(page.texts('li')).toEqual([]);
    page.http.expectOne(DETAILS).flush({}, { status: 503, statusText: 'No disponible' });
    await page.stable();

    const jacket = page.card(JACKET.sku);
    expect(page.texts('li', jacket)).toEqual(['Atributos no disponibles']);
    expect(page.texts('.price', jacket)).toEqual(['$89.990']);
    expect(jacket.querySelector('img')?.getAttribute('src')).toBe('/assets/products/generic.webp');
    expect(page.texts('legend')).toEqual(['Disponibilidad', 'Precio']);
    await page.click(JACKET.name);
    expect(page.text('dialog p')).toBe('Los atributos de este producto no están disponibles.');

    await page.click('Reintentar', page.element.querySelector('.notice.warn') ?? undefined);
    await page.answer();
    expect(page.texts('li', page.card(JACKET.sku))).toContain('Material: Nylon');
    expect(page.element.querySelector('.notice')).toBeNull();
  });
});

describe('búsqueda, filtros y orden', () => {
  it.each([
    ['chaqueta', [JACKET.name]],
    ['TAZON', [MUG.name]],
    ['montaña mochila', [PACK.name]],
    ['bot-014', [BOOTS.name]],
    ['chaqueta mochila', []],
  ])('?q=%s busca en el nombre y el SKU', async (query, names) => {
    const page = await setup({ url: `/?q=${encodeURIComponent(query)}` });
    await page.answer();

    expect(page.names()).toEqual(names);
    expect(page.text('.results p')).toBe(`${String(names.length)} de 4 productos para "${query}"`);
    expect(page.element.querySelector('.manifest')).toBeNull();

    await page.click('Quitar búsqueda');
    await vi.waitFor(async () => {
      await page.stable();
      expect(page.names()).toHaveLength(4);
    });
    expect(TestBed.inject(Router).url).toBe('/');
  });

  const choose = async (page: Page, label: string) => {
    const option = page.all('label').find((one) => one.textContent.trim().startsWith(label));
    option?.querySelector('input')?.click();
    await page.stable();
  };

  it.each([
    ['Disponibles', [BOOTS.name, JACKET.name, MUG.name]],
    ['Pocas unidades', [JACKET.name]],
    ['Sin stock', [PACK.name]],
    ['Todos', [BOOTS.name, JACKET.name, PACK.name, MUG.name]],
  ])('disponibilidad "%s"', async (label, names) => {
    const page = await setup();
    await page.answer();
    await choose(page, 'Sin stock');
    await choose(page, label);

    expect(page.names()).toEqual(names);
  });

  it('categoría y marca salen de los productos y se combinan', async () => {
    const page = await setup();
    await page.answer();
    expect(page.texts('fieldset label')).toEqual([
      'Todos 4',
      'Disponibles 3',
      'Pocas unidades 1',
      'Sin stock 1',
      'Calzado 1',
      'Ropa 2',
      'Nevado 1',
      'Ruta Sur 1',
    ]);

    await choose(page, 'Ropa');
    expect(page.names()).toEqual([JACKET.name, PACK.name]);
    await choose(page, 'Calzado');
    expect(page.names()).toEqual([BOOTS.name, JACKET.name, PACK.name]);
    await choose(page, 'Nevado');
    expect(page.names()).toEqual([PACK.name]);
    expect(page.text('.toggle')).toBe('Filtros · 3');
    await choose(page, 'Nevado');
    await choose(page, 'Calzado');
    expect(page.names()).toEqual([JACKET.name, PACK.name]);
  });

  it('un catálogo sin categorías ni marcas no muestra esos filtros', async () => {
    const page = await setup();
    await page.answer(CATALOG, { products: [], next_after: null });

    expect(page.texts('legend')).toEqual(['Disponibilidad', 'Precio']);
  });

  it('el rango de precio incluye sus extremos, y vacío no limita', async () => {
    const page = await setup();
    await page.answer();

    await page.type('[aria-label="Precio desde"]', '54990');
    expect(page.names()).toEqual([BOOTS.name, JACKET.name, PACK.name]);
    await page.type('[aria-label="Precio hasta"]', '89990');
    expect(page.names()).toEqual([JACKET.name, PACK.name]);
    expect(page.text('.toggle')).toBe('Filtros · 1');
    await page.type('[aria-label="Precio desde"]', '');
    expect(page.names()).toEqual([JACKET.name, PACK.name, MUG.name]);

    await page.type('[aria-label="Precio hasta"]', '1');
    expect(page.text('.grid')).toBe('Ningún producto coincide.');
    await page.click('Quitar filtros');
    expect(page.names()).toHaveLength(4);
    expect(page.text('.toggle')).toBe('Filtros');
  });

  it('el precio se escribe con el formato de la tienda, y el campo conserva lo escrito', async () => {
    const page = await setup();
    await page.answer();
    const min = () => page.element.querySelector<HTMLInputElement>('[aria-label="Precio desde"]');

    for (const text of ['8', '89', '89.', '89.9', '89.99', '89.990']) {
      await page.type('[aria-label="Precio desde"]', text);
      expect(min()?.value).toBe(text);
    }
    expect(page.names()).toEqual([BOOTS.name, JACKET.name]);
    expect(min()?.getAttribute('aria-invalid')).toBe('false');

    await page.type('[aria-label="Precio desde"]', 'caro');
    expect(page.names()).toHaveLength(4);
    expect(min()?.getAttribute('aria-invalid')).toBe('true');

    await page.type('[aria-label="Precio desde"]', '89.990');
    await page.click('Quitar filtros');
    expect(min()?.value).toBe('');
  });

  it('"Primero lo que falta" pone lo agotado, después lo escaso y luego lo demás', async () => {
    const page = await setup();
    await page.answer();

    await page.click('Primero lo que falta');
    expect(page.names()).toEqual([PACK.name, JACKET.name, BOOTS.name, MUG.name]);

    await page.click('Primero lo que falta');
    expect(page.names()).toEqual([BOOTS.name, JACKET.name, PACK.name, MUG.name]);
  });

  it('en ventanas angostas los filtros se abren con un botón', async () => {
    const page = await setup();
    await page.answer();
    const toggle = page.element.querySelector<HTMLElement>('.toggle');
    expect(toggle?.getAttribute('aria-expanded')).toBe('false');

    toggle?.click();
    await page.stable();

    expect(toggle?.getAttribute('aria-expanded')).toBe('true');
    expect(page.element.querySelector('of-catalog-filters')?.classList).toContain('open');
  });
});

describe('foco', () => {
  const adjust = (page: Page) => page.button('Ajustar stock', page.card(JACKET.sku));

  it('sigue en la tarjeta que cambió de lugar', async () => {
    const page = await setup();
    await page.answer();
    await page.click('Primero lo que falta');
    const button = adjust(page);
    button.focus();

    await page.send(moved(JACKET.sku, 5, 5));

    expect(page.names()[0]).toBe(JACKET.name);
    expect(document.activeElement).toBe(button);
  });

  it('no vuelve a la vista si el usuario ya lo había sacado', async () => {
    const page = await setup();
    await page.answer();
    const button = adjust(page);
    button.focus();
    button.blur();
    await Promise.resolve();

    await page.send(moved(BOOTS.sku, 30, 2));

    expect(document.activeElement).toBe(document.body);
  });
});

describe('cambios en vivo', () => {
  it('un aviso de stock actualiza la tarjeta sin volver a leer, la resalta y lo anuncia', async () => {
    const page = await setup();
    await page.answer();
    vi.useFakeTimers();

    await page.send(moved(JACKET.sku, 5, 3));
    expect(count(page, JACKET.sku)).toBe('2 libres, 3 apartadas');
    expect(page.card(JACKET.sku).classList).toContain('changed');
    expect(page.card(BOOTS.sku).classList).not.toContain('changed');
    expect(page.text('[aria-live]')).toBe('Chaqueta cortaviento: 2 disponibles');

    // Otro cambio antes de los 2 s vuelve a contar desde cero.
    vi.advanceTimersByTime(HIGHLIGHT_MS - 1);
    await page.send(moved(JACKET.sku, 5, 4));
    await page.send(moved(BOOTS.sku, 30, 2));
    vi.advanceTimersByTime(HIGHLIGHT_MS - 1);
    await page.stable();
    expect(page.card(JACKET.sku).classList).toContain('changed');
    vi.advanceTimersByTime(1);
    await page.stable();
    expect(page.card(JACKET.sku).classList).not.toContain('changed');

    page.http.expectNone(PRODUCTS);
  });

  it('un despacho cambia la bodega sin anunciar lo disponible, que sigue igual', async () => {
    const page = await setup();
    await page.answer();

    await page.send(moved(JACKET.sku, 4, 1));
    expect(count(page, JACKET.sku)).toBe('3 libres, 1 apartada');
    expect(page.text('[aria-live]')).toBe('');
    expect(page.element.querySelector('.changed')).toBeNull();

    await page.send(moved(JACKET.sku, 2, 1));
    expect(count(page, JACKET.sku)).toBe('1 libre, 1 apartada');
    expect(page.text('[aria-live]')).toBe('Chaqueta cortaviento: 1 disponible');
  });

  it('un aviso repetido o que no es de stock no cambia nada', async () => {
    const page = await setup();
    await page.answer();

    await page.send(moved(JACKET.sku, 5, 2));
    await page.send(stockEvent(JACKET.sku, { new_price: '1.00' }));

    expect(count(page, JACKET.sku)).toBe('3 libres, 2 apartadas');
    expect(page.element.querySelector('.changed')).toBeNull();
  });

  it('un cambio de precio actualiza la tarjeta y la ficha, lo resalta 2 s y lo anuncia', async () => {
    const page = await setup();
    await page.answer();
    await page.click(JACKET.name);
    vi.useFakeTimers();
    const shown = () => page.card(JACKET.sku).querySelector('.price');

    await page.send(repriced(JACKET.sku, '79990.00'));

    expect(shown()?.textContent).toBe('$79.990');
    expect(page.text('dialog .figure')).toBe('$79.990');
    expect(shown()?.classList).toContain('changed');
    expect(page.card(JACKET.sku).classList).not.toContain('changed');
    expect(page.card(BOOTS.sku).querySelector('.changed')).toBeNull();
    expect(page.text('[aria-live]')).toBe('Chaqueta cortaviento: ahora cuesta $79.990');
    expect(count(page, JACKET.sku)).toBe('3 libres, 2 apartadas');

    // El stock se resalta por su cuenta: no alarga ni corta el resalte del precio.
    vi.advanceTimersByTime(HIGHLIGHT_MS - 1);
    await page.send(moved(JACKET.sku, 5, 3));
    expect(shown()?.classList).toContain('changed');
    vi.advanceTimersByTime(1);
    await page.stable();
    expect(shown()?.classList).not.toContain('changed');
    expect(page.card(JACKET.sku).classList).toContain('changed');
    expect(shown()?.textContent).toBe('$79.990');

    page.http.expectNone(PRODUCTS);
  });

  it('un precio atrasado no reemplaza a uno más nuevo, ni después de volver a leer', async () => {
    const page = await setup();
    await page.answer();
    const shown = () => page.texts('.price', page.card(JACKET.sku));

    await page.send(repriced(JACKET.sku, '79990.00', 20));
    await page.send(repriced(JACKET.sku, '84990.00', 10));
    expect(shown()).toEqual(['$79.990']);

    await page.send({ type: 'reload' });
    await page.answer([{ ...JACKET, price: '79990.00' }]);
    await page.send(repriced(JACKET.sku, '84990.00', 10));
    expect(shown()).toEqual(['$79.990']);

    // Los eventos antiguos no traen posición: se aplican, como hace el servidor.
    await page.send(repriced(JACKET.sku, '69990.00', null));
    expect(shown()).toEqual(['$69.990']);
    await page.send(repriced(JACKET.sku, '59990.00', 21));
    expect(shown()).toEqual(['$59.990']);
  });

  it.each([{}, { new_price: '1' }, { new_currency: 'CLP' }])(
    'un cambio de precio sin sus datos se ignora y no tapa al siguiente: %j',
    async (payload) => {
      const page = await setup();
      await page.answer();

      await page.send(productEvent('ProductPriceChanged', JACKET.sku, payload, 30));
      expect(page.texts('.price', page.card(JACKET.sku))).toEqual(['$89.990']);

      await page.send(repriced(JACKET.sku, '79990.00', 29));
      expect(page.texts('.price', page.card(JACKET.sku))).toEqual(['$79.990']);
    },
  );

  it('un cambio de precio y uno de stock durante una lectura se conservan los dos', async () => {
    const page = await setup();
    await page.send(repriced(JACKET.sku, '79990.00'));
    await page.send(moved(JACKET.sku, 5, 5));

    await page.answer();

    expect(page.texts('.price', page.card(JACKET.sku))).toEqual(['$79.990']);
    expect(count(page, JACKET.sku)).toBe('0 libres, 5 apartadas');
  });

  it('una lectura que ya iba en camino no pisa un aviso más nuevo', async () => {
    const page = await setup();
    await page.send(moved(JACKET.sku, 5, 5));

    await page.answer();

    expect(count(page, JACKET.sku)).toBe('0 libres, 5 apartadas');
  });

  it('un aviso anterior a la lectura no la pisa', async () => {
    const page = await setup();
    await page.answer();
    await page.send(moved(JACKET.sku, 5, 5));

    await page.send({ type: 'reload' });
    await page.answer([product(JACKET.sku, JACKET.name, JACKET.price, 9, 1)]);

    expect(count(page, JACKET.sku)).toBe('8 libres, 1 apartada');
  });

  it('dos lecturas seguidas: solo vale la última', async () => {
    const page = await setup();
    await page.answer();

    await page.send({ type: 'reload' });
    await page.send({ type: 'reload' });

    for (const url of [PRODUCTS, DETAILS]) {
      const reads = page.http.match(({ urlWithParams }) => urlWithParams === url);
      expect(reads.map(({ cancelled }) => cancelled)).toEqual([true, false]);
    }
  });

  it('un producto que no conoce, o "reload", vuelve a leer las dos APIs', async () => {
    const page = await setup();
    await page.answer([JACKET]);

    await page.send(moved(MUG.sku, 40, 0));
    await page.answer([JACKET, MUG]);
    expect(page.names()).toEqual([JACKET.name, MUG.name]);

    await page.send({ type: 'reload' });
    await page.answer([MUG]);
    expect(page.names()).toEqual([MUG.name]);
  });

  it('una foto que falló se vuelve a pedir al leer el catálogo, no con cada aviso', async () => {
    const page = await setup();
    await page.answer();
    const photo = () => page.card(JACKET.sku).querySelector('img');
    photo()?.dispatchEvent(new Event('error'));
    await page.stable();
    expect(photo()?.getAttribute('src')).toBe('/assets/products/generic.webp');

    await page.send(moved(JACKET.sku, 5, 3));
    expect(photo()?.getAttribute('src')).toBe('/assets/products/generic.webp');

    await page.send({ type: 'reload' });
    await page.answer(CATALOG, structuredClone(DETAILS_PAGE));
    expect(photo()?.getAttribute('src')).toBe(IMAGE.url);
  });

  it('si el servidor rechaza la suscripción lo dice y deja pedirla de nuevo', async () => {
    const page = await setup();
    await page.answer();

    await page.send({ type: 'unavailable', code: 'too_many_subscriptions' });
    expect(page.text('.notice')).toContain('Los cambios de precio y stock no llegan en vivo.');

    await page.click('Volver a conectar');
    expect(page.stock).toHaveBeenCalledTimes(2);
    expect(page.element.querySelector('.notice')).toBeNull();
  });

  it('al salir de la vista no quedan temporizadores', async () => {
    const page = await setup();
    await page.answer();
    vi.useFakeTimers();
    await page.send(moved(JACKET.sku, 5, 3));
    expect(vi.getTimerCount()).toBeGreaterThan(0);

    page.leave();

    expect(vi.getTimerCount()).toBe(0);
  });
});

describe('permisos', () => {
  it('sin stock:read solo dice cuántas hay disponibles y no sigue el stock', async () => {
    const page = await setup({ without: ['stock:read'] });
    await page.answer([JACKET, product('LMT-009', 'Edición limitada', '5000.00', 1)]);

    expect(page.text('h1')).toBe('Catálogo');
    expect(page.element.querySelector('.manifest')).toBeNull();
    expect(count(page, JACKET.sku)).toBe('3 disponibles');
    expect(count(page, 'LMT-009')).toBe('1 disponible');
    expect(page.stock).not.toHaveBeenCalled();

    await page.click(JACKET.name);
    expect(page.texts('dialog dt')).not.toContain('En bodega');
  });

  it('sin stock:adjust no hay botones para ajustar', async () => {
    const page = await setup({ without: ['stock:adjust'] });
    await page.answer();
    await page.click(JACKET.name);

    expect(page.texts('button')).not.toContain('Ajustar stock');
  });
});

describe('agregar al carrito', () => {
  const CARTS = 'https://orders.test/carts';
  const cartOf = (quantity: number, cart_id = 'c-1') =>
    ({
      cart_id,
      items: quantity > 0 ? [{ sku: JACKET.sku, quantity }] : [],
      order_id: null,
      seconds_left: 7200,
    }) as unknown as CartOut;
  const remember = (quantity: number) => {
    const items = [{ sku: JACKET.sku, quantity }];
    localStorage.setItem('orderflow.cart', JSON.stringify({ cart_id: 'c-1', items }));
  };
  const toasts = () =>
    TestBed.inject(Toasts)
      .visible()
      .map(({ text }) => text);

  async function open(options?: Options) {
    const page = await setup(options);
    const call = async (method: string, url: string) => {
      // El almacén envía cada petición cuando termina la anterior.
      const request = await vi.waitFor(() => page.http.expectOne({ method, url }));
      return {
        body: request.request.body as unknown,
        reply: async (body: object, status = 200) => {
          if (status === 0) request.error(new ProgressEvent('error'));
          else request.flush(body, { status, statusText: 'Respuesta' });
          await page.stable();
        },
      };
    };
    const add = (name: string) =>
      page.element.querySelector<HTMLElement>(`[aria-label="Agregar ${name} al carrito"]`);
    return {
      ...page,
      call,
      add,
      openDialog: async (name = JACKET.name) => {
        add(name)?.click();
        await page.stable();
      },
      units: (value: string) => page.type('dialog input', value),
      send: async () => {
        page.element.querySelector('dialog form')?.dispatchEvent(new Event('submit'));
        await page.stable();
      },
      aria: () => page.element.querySelector('dialog .primary')?.getAttribute('aria-disabled'),
      problem: () => page.text('#add-problem'),
      event: page.send,
    };
  }

  it('pide la cantidad, arma el carrito y lo confirma', async () => {
    const page = await open();
    await page.answer();

    await page.openDialog();
    expect(page.text('dialog h2')).toBe('Agregar Chaqueta cortaviento al carrito');
    expect(page.text('#add-note')).toBe('$89.990 cada uno. Quedan 3 disponibles.');
    await page.units('2');
    await page.send();
    expect(page.text('dialog .primary')).toBe('Agregando…');
    expect(page.element.querySelector<HTMLInputElement>('dialog input')?.readOnly).toBe(true);
    // Un segundo envío mientras se espera no agrega dos veces.
    await page.send();

    await (await page.call('POST', CARTS)).reply(cartOf(0), 201);
    const item = await page.call('POST', `${CARTS}/c-1/items`);
    expect(item.body).toEqual({ sku: JACKET.sku, quantity: 2 });
    await item.reply(cartOf(2));

    await vi.waitFor(() => {
      expect(toasts()).toEqual(['Agregaste 2 × Chaqueta cortaviento al carrito']);
    });
    await page.stable();
    expect(page.element.querySelector('dialog')).toBeNull();
    page.http.verify();
  });

  it('desde la ficha también se agrega, y cerrar no envía nada', async () => {
    const page = await open();
    await page.answer();
    await page.click(JACKET.name);
    await page.click('Agregar al carrito');
    expect(page.texts('dialog h2')).toEqual(['Agregar Chaqueta cortaviento al carrito']);

    // Escape: el navegador avisa con `close`.
    page.element.querySelector('dialog')?.dispatchEvent(new Event('close'));
    await page.stable();
    expect(page.element.querySelector('dialog')).toBeNull();

    await page.openDialog();
    await page.click('Volver');
    expect(page.element.querySelector('dialog')).toBeNull();
    page.http.verify();
  });

  it('un producto agotado lo dice y no se puede agregar', async () => {
    const page = await open();
    await page.answer();
    expect(page.button('Sin stock', page.card(PACK.sku)).disabled).toBe(true);

    await page.click(PACK.name);
    const dialog = page.element.querySelector('dialog') ?? undefined;
    expect(page.button('Sin stock', dialog).disabled).toBe(true);
  });

  it('sin permiso para usar un carrito no hay botones para agregar', async () => {
    const page = await open({ without: ['carts:use_own'] });
    await page.answer();
    expect(page.add(JACKET.name)).toBeNull();
    await page.click(JACKET.name);
    expect(page.texts('button')).not.toContain('Agregar al carrito');
    expect(page.texts('button')).not.toContain('Sin stock');
  });

  it('solo deja enviar una cantidad entera que alcance, y sigue el stock en vivo', async () => {
    const page = await open();
    await page.answer();
    await page.openDialog();

    for (const [value, problem] of [
      ['4', 'Puedes agregar hasta 3'],
      ['0', 'Escribe un número entero desde 1'],
      ['1.5', 'Escribe un número entero desde 1'],
      ['', ''],
    ] as const) {
      await page.units(value);
      expect(page.problem()).toBe(problem);
      expect(page.aria()).toBe('true');
      await page.send();
    }
    page.http.verify();

    await page.units('3');
    expect(page.aria()).toBe('false');
    await page.event(moved(JACKET.sku, 5, 4));
    expect(page.text('#add-note')).toContain('Queda 1 disponible.');
    expect(page.problem()).toBe('Puedes agregar hasta 1');
    await page.event(moved(JACKET.sku, 5, 5));
    expect(page.problem()).toBe('No quedan más unidades para agregar');
  });

  it('cuenta lo que ya está en el carrito', async () => {
    remember(2);
    const page = await open();
    await page.answer();
    void TestBed.inject(CartStore).load();
    await (await page.call('GET', `${CARTS}/c-1`)).reply(cartOf(2));
    await page.openDialog();

    expect(page.text('#add-note')).toContain('Quedan 3 disponibles, y ya tienes 2 en el carrito.');
    await page.units('2');
    expect(page.problem()).toBe('Puedes agregar hasta 1');
  });

  it('si el carrito había vencido, avisa que se armó de nuevo', async () => {
    remember(1);
    const page = await open();
    await page.answer();
    await page.openDialog();
    await page.send();
    await (await page.call('GET', `${CARTS}/c-1`)).reply({ error: 'CartExpiredError' }, 410);
    await (await page.call('POST', CARTS)).reply(cartOf(0, 'c-2'), 201);
    const item = await page.call('POST', `${CARTS}/c-2/items`);
    expect(item.body).toEqual({ sku: JACKET.sku, quantity: 2 });
    await item.reply(cartOf(2, 'c-2'));

    await vi.waitFor(() => {
      expect(toasts()).toEqual([
        'Tu carrito había vencido: lo armamos de nuevo con los precios de hoy. Agregaste 1 × Chaqueta cortaviento',
      ]);
    });
  });

  it('con una compra sin resultado no agrega y lo explica', async () => {
    const page = await open();
    await page.answer();
    vi.spyOn(TestBed.inject(CartStore), 'add').mockResolvedValue('locked');
    await page.openDialog();
    await page.send();
    await vi.waitFor(() => {
      expect(page.problem()).toContain('Tu compra se está procesando');
    });
    // Al cambiar la cantidad, el mensaje del intento anterior ya no corresponde.
    await page.units('2');
    expect(page.problem()).toBe('');
  });

  it('si falla lo dice en el diálogo, y distingue cuando no se sabe si se agregó', async () => {
    remember(1);
    const page = await open();
    await page.answer();
    void TestBed.inject(CartStore).load();
    await (await page.call('GET', `${CARTS}/c-1`)).reply(cartOf(1));
    await page.openDialog();

    await page.send();
    const rejected = { error: 'InsufficientStockError', detail: 'No alcanza el stock' };
    await (await page.call('POST', `${CARTS}/c-1/items`)).reply(rejected, 422);
    await (await page.call('GET', `${CARTS}/c-1`)).reply(cartOf(1));
    await vi.waitFor(() => {
      expect(page.problem()).toBe('No alcanza el stock');
    });

    await page.send();
    await (await page.call('POST', `${CARTS}/c-1/items`)).reply({}, 0);
    await (await page.call('GET', `${CARTS}/c-1`)).reply({}, 0);
    await vi.waitFor(() => {
      expect(page.problem()).toContain('No sabemos si se agregó');
    });
    page.http.verify();
  });

  it.each([
    [201, 'Agregaste 1 × Chaqueta cortaviento al carrito'],
    [500, /^Chaqueta cortaviento: /],
  ])(
    'si se cierra antes de la respuesta (%i), el resultado se avisa igual',
    async (status, text) => {
      const page = await open();
      await page.answer();
      await page.openDialog();
      await page.send();
      await page.click('Volver');
      await (await page.call('POST', CARTS)).reply(cartOf(0), status);
      if (status === 201) {
        await (await page.call('POST', `${CARTS}/c-1/items`)).reply(cartOf(1));
      }
      await vi.waitFor(() => {
        expect(toasts()).toEqual([expect.stringMatching(text)]);
      });
    },
  );
});

describe('ficha del producto', () => {
  it('muestra la descripción y todos los atributos', async () => {
    const page = await setup();
    await page.answer();

    await page.click(BOOTS.name);
    expect(page.text('dialog p')).toBe('Este producto todavía no tiene descripción.');
    expect(page.texts('dialog dt').slice(0, 6)).toEqual([
      'Categoría',
      'Constructor',
      'Impermeable',
      'Marca',
      'Peso kg',
      'Vegano',
    ]);
    expect(page.texts('dialog dd').slice(0, 6)).toEqual([
      'Calzado',
      'A mano',
      'Sí',
      'Nevado, Sur',
      '1,5',
      'No',
    ]);
    await page.click('Volver');
    expect(page.element.querySelector('dialog')).toBeNull();

    await page.click(JACKET.name);
    expect(page.text('dialog p')).toBe('Corta el viento.');
    expect(page.texts('dialog dt')).toContain('Marca');
    page.element.querySelector('dialog')?.dispatchEvent(new Event('close'));
    await page.stable();
    expect(page.element.querySelector('dialog')).toBeNull();
  });

  it('desde la ficha se pasa al ajuste de stock', async () => {
    const page = await setup();
    await page.answer();
    await page.click(JACKET.name);

    await page.click('Ajustar stock', page.element.querySelector('dialog') ?? undefined);

    expect(page.texts('dialog h2')).toEqual(['Ajustar stock de Chaqueta cortaviento']);

    // Escape: el navegador avisa con `close`.
    page.element.querySelector('dialog')?.dispatchEvent(new Event('close'));
    await page.stable();
    expect(page.element.querySelector('dialog')).toBeNull();
  });
});

describe('ajuste de stock', () => {
  const URL = `${PRODUCTS}/${JACKET.sku}/stock-adjustments`;

  async function openAdjust() {
    const page = await setup();
    await page.answer();
    await page.click('Ajustar stock', page.card(JACKET.sku));
    const submit = () =>
      page.element.querySelector('dialog form')?.dispatchEvent(new Event('submit'));
    return {
      page,
      submit,
      save: () => page.element.querySelector<HTMLButtonElement>('[type=submit]'),
    };
  }

  it('anticipa cómo queda la bodega, guarda y vuelve a leer', async () => {
    const { page, submit, save } = await openAdjust();
    expect(page.text('#adjust-preview')).toBe('En bodega hay 5. Apartadas en órdenes: 2.');

    for (const [invalid, reason] of [
      ['0', 'Escribe un número entero distinto de 0'],
      ['1.5', 'Escribe un número entero distinto de 0'],
      ['', ''],
    ] as const) {
      await page.type('dialog input', invalid);
      expect(save()?.disabled).toBe(true);
      expect(page.text('[role=alert]')).toBe(reason);
    }
    submit();
    page.http.expectNone(URL);

    await page.type('dialog input', '7');
    expect(page.text('#adjust-preview')).toBe(
      'En bodega pasará de 5 a 12. Apartadas en órdenes: 2.',
    );
    submit();
    submit();
    await page.stable();
    expect(save()?.textContent.trim()).toBe('Guardando…');

    const request = page.http.expectOne(URL);
    expect(request.request.body).toEqual({ change: 7 });
    request.flush({ ...JACKET, on_hand: 12, available: 10 });
    await vi.waitFor(async () => {
      await page.stable();
      expect(page.element.querySelector('dialog')).toBeNull();
    });
    await page.answer([{ ...JACKET, on_hand: 12, available: 10 }]);
    expect(count(page, JACKET.sku)).toBe('10 libres, 2 apartadas');
    expect(TestBed.inject(Toasts).visible()).toMatchObject([
      { text: 'Stock ajustado: Chaqueta cortaviento' },
    ]);
  });

  it('advierte antes de enviar si se retira más de lo disponible', async () => {
    const { page } = await openAdjust();

    await page.type('dialog input', '-3');
    expect(page.text('[role=alert]')).toBe('');
    await page.type('dialog input', '-4');
    expect(page.text('[role=alert]')).toContain('No puedes retirar más unidades');
    expect(page.text('#adjust-preview')).toBe('En bodega hay 5. Apartadas en órdenes: 2.');
    expect(page.element.querySelector('dialog input')?.getAttribute('aria-invalid')).toBe('true');
  });

  it('un aviso en vivo que llega antes que la respuesta no cambia lo que se está guardando', async () => {
    const { page, submit } = await openAdjust();
    await page.type('dialog input', '-3');
    submit();

    await page.send(moved(JACKET.sku, 2, 2));

    expect(page.text('#adjust-preview')).toBe(
      'En bodega pasará de 5 a 2. Apartadas en órdenes: 2.',
    );
    expect(page.text('[role=alert]')).toBe('');
  });

  const UNKNOWN = 'No sabemos si el ajuste se guardó. Guárdalo de nuevo: no se aplicará dos veces';
  const REPLAYED = { headers: { 'Idempotent-Replayed': 'true' } };

  function field(page: Page) {
    const input = page.element.querySelector<HTMLInputElement>('dialog input');
    if (!input) throw new Error('El diálogo está cerrado');
    return input;
  }

  /** La única petición de ajuste en curso, con su clave. */
  function sent(page: Page) {
    const call = page.http.expectOne(URL);
    return { call, key: call.request.headers.get('Idempotency-Key') };
  }

  async function lose(page: Page, call = sent(page).call) {
    call.error(new ProgressEvent('error'));
    await vi.waitFor(async () => {
      await page.stable();
      expect(page.text('[role=alert]')).toBe(UNKNOWN);
    });
  }

  async function closed(page: Page) {
    await vi.waitFor(async () => {
      await page.stable();
      expect(page.element.querySelector('dialog')).toBeNull();
    });
  }

  async function reopen(page: Page) {
    await page.click('Volver');
    await page.click('Ajustar stock', page.card(JACKET.sku));
  }

  it('sin saber si se guardó, conserva la cantidad y la repite con la misma clave', async () => {
    const { page, submit, save } = await openAdjust();
    const preview = () => page.text('#adjust-preview');
    await page.type('dialog input', '10');
    submit();
    const first = sent(page);
    await lose(page, first.call);
    // La bodega ya incluye el ajuste: no se anuncia otra suma.
    await page.answer([{ ...JACKET, on_hand: 15, available: 13 }]);
    expect(preview()).toBe('En bodega hay 15. Apartadas en órdenes: 2.');
    expect([field(page).value, field(page).readOnly]).toEqual(['10', true]);
    expect(page.texts('dialog button')).toEqual(['Guardar ajuste', 'Volver']);
    expect(save()?.disabled).toBe(false);

    submit();
    await page.stable();
    expect(preview()).toBe('En bodega hay 15. Apartadas en órdenes: 2.');
    expect(page.text('[role=alert]')).toBe('');
    const second = sent(page);
    expect(second.key).toBe(first.key);
    expect(second.call.request.body).toEqual({ change: 10 });
    second.call.flush({ ...JACKET, on_hand: 15, available: 13 }, REPLAYED);

    await closed(page);
    expect(TestBed.inject(Toasts).visible()).toMatchObject([
      {
        text: 'El ajuste ya estaba guardado y no se repitió: Chaqueta cortaviento, 15 en bodega',
      },
    ]);
  });

  it('un 403 al repetir no dice qué pasó con el primer envío: conserva la clave', async () => {
    const { page, submit } = await openAdjust();
    await page.type('dialog input', '10');
    submit();
    const first = sent(page);
    await lose(page, first.call);
    expect(field(page).getAttribute('aria-invalid')).toBe('false');

    submit();
    const second = sent(page);
    second.call.flush({ error: 'Forbidden' }, { status: 403, statusText: 'Forbidden' });
    await vi.waitFor(async () => {
      await page.stable();
      expect(page.text('[role=alert]')).toBe(UNKNOWN);
    });
    submit();

    expect([second.key, sent(page).key]).toEqual([first.key, first.key]);
  });

  it('dos ajustes iguales a propósito llevan dos claves', async () => {
    const { page, submit } = await openAdjust();
    const keys: (string | null)[] = [];
    for (let time = 0; time < 2; time++) {
      await page.type('dialog input', '10');
      submit();
      const { call, key } = sent(page);
      keys.push(key);
      call.flush(JACKET);
      await closed(page);
      await page.answer();
      await page.click('Ajustar stock', page.card(JACKET.sku));
      expect([field(page).value, field(page).readOnly]).toEqual(['', false]);
    }

    expect(keys[0]).toBeTruthy();
    expect(keys[1]).not.toBe(keys[0]);
  });

  it('un retiro que ya se descontó se puede repetir aunque no alcance el stock', async () => {
    const { page, submit, save } = await openAdjust();
    await page.type('dialog input', '-3');
    submit();
    await lose(page);
    await page.answer([{ ...JACKET, on_hand: 2, available: 0 }]);

    expect(page.text('[role=alert]')).toBe(UNKNOWN);
    expect(save()?.disabled).toBe(false);
  });

  it('cerrar y volver a abrir conserva un ajuste sin resultado', async () => {
    const { page, submit } = await openAdjust();
    await page.type('dialog input', '10');
    submit();
    const first = sent(page);
    await lose(page, first.call);
    await page.answer();

    await reopen(page);

    expect([field(page).value, field(page).readOnly]).toEqual(['10', true]);
    expect(page.text('[role=alert]')).toBe(UNKNOWN);
    submit();
    expect(sent(page).key).toBe(first.key);
  });

  it('salir de la vista y volver conserva un ajuste sin resultado', async () => {
    const { page, submit } = await openAdjust();
    await page.type('dialog input', '10');
    submit();
    const first = sent(page);
    await lose(page, first.call);
    page.leave();

    const again = TestBed.createComponent(CatalogPageComponent);
    await again.whenStable();
    page.http.match(PRODUCTS).forEach((call) => {
      if (!call.cancelled) call.flush([JACKET]);
    });
    await again.whenStable();
    const element = again.nativeElement as HTMLElement;
    [...element.querySelectorAll('button')]
      .find((button) => button.textContent.trim() === 'Ajustar stock')
      ?.click();
    await again.whenStable();
    expect(element.querySelector<HTMLInputElement>('dialog input')?.value).toBe('10');
    element.querySelector('dialog form')?.dispatchEvent(new Event('submit'));

    expect(sent(page).key).toBe(first.key);
  });

  describe('si se cierra y se abre mientras se guarda', () => {
    async function reopened() {
      const { page, submit, save } = await openAdjust();
      await page.type('dialog input', '10');
      submit();
      await reopen(page);
      return { page, submit, save };
    }

    it('sigue esperando el mismo envío y se cierra al guardarse', async () => {
      const { page, submit, save } = await reopened();
      expect(save()?.textContent.trim()).toBe('Guardando…');
      expect([field(page).value, field(page).readOnly]).toEqual(['10', true]);
      expect(page.text('#adjust-preview')).toBe(
        'En bodega pasará de 5 a 15. Apartadas en órdenes: 2.',
      );
      submit();

      sent(page).call.flush({ ...JACKET, on_hand: 15, available: 13 });

      await closed(page);
    });

    it('un rechazo deja corregir la cantidad y el siguiente envío lleva otra clave', async () => {
      const { page, submit } = await reopened();
      const first = sent(page);
      first.call.flush(
        { error: 'InvalidStockOperationError', detail: 'x' },
        { status: 409, statusText: 'Conflict' },
      );
      await vi.waitFor(async () => {
        await page.stable();
        expect(page.text('[role=alert]')).toBe('No se pudo aplicar el ajuste');
      });
      expect([field(page).value, field(page).readOnly]).toEqual(['10', false]);

      await page.type('dialog input', '9');
      submit();

      const second = sent(page);
      expect(second.call.request.body).toEqual({ change: 9 });
      expect(second.key).not.toBe(first.key);
    });
  });

  it.each([
    [409, 'InsufficientStockError', 'x', /^No puedes retirar más unidades/],
    [409, 'InvalidStockOperationError', 'x', 'No se pudo aplicar el ajuste'],
    [404, 'ProductNotFoundError', 'x', 'No encontramos el producto'],
    [422, 'InvalidRequestError', 'x', 'Revisa los datos ingresados'],
    [422, 'InvalidQuantityError', 'La cantidad es muy grande', 'La cantidad es muy grande'],
    [422, 'InvalidQuantityError', null, /^No pudimos completar la operación/],
    [403, 'Forbidden', 'x', /^No pudimos completar la operación/],
  ])('%i %s deja el diálogo abierto con su mensaje', async (status, error, detail, message) => {
    const { page, submit } = await openAdjust();
    await page.type('dialog input', '1');
    submit();

    page.http.expectOne(URL).flush({ error, detail }, { status, statusText: 'Error' });
    await vi.waitFor(async () => {
      await page.stable();
      expect(page.text('[role=alert]')).toMatch(message);
    });
    await page.answer();
    expect([field(page).value, field(page).readOnly]).toEqual(['1', false]);

    await page.type('dialog input', '2');
    expect(page.text('[role=alert]')).toBe('');
  });

  it.each([
    [409, 'IdempotencyKeyInProgressError'],
    [500, 'InternalServerError'],
    [503, 'ServiceUnavailable'],
  ])('%i %s no asegura que no se guardó: conserva la clave', async (status, error) => {
    const { page, submit } = await openAdjust();
    await page.type('dialog input', '1');
    submit();
    const first = sent(page);

    first.call.flush({ error }, { status, statusText: 'Error' });
    await vi.waitFor(async () => {
      await page.stable();
      expect(page.text('[role=alert]')).toBe(UNKNOWN);
    });
    submit();

    expect(sent(page).key).toBe(first.key);
  });

  it.each([
    ['guardado', { status: 200, statusText: 'OK' }, 'Stock ajustado: Chaqueta cortaviento'],
    ['fallido', { status: 500, statusText: 'Error' }, `Chaqueta cortaviento: ${UNKNOWN}`],
  ])('si se cierra antes de la respuesta, avisa el resultado %s', async (_, status, text) => {
    const { page, submit } = await openAdjust();
    await page.type('dialog input', '1');
    submit();
    await page.click('Volver');
    expect(page.element.querySelector('dialog')).toBeNull();

    page.http.expectOne(URL).flush({}, status);

    await vi.waitFor(() => {
      expect(TestBed.inject(Toasts).visible()).toMatchObject([{ text }]);
    });
  });
});
