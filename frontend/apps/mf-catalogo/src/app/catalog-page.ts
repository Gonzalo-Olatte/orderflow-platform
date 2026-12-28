import { NgTemplateOutlet } from '@angular/common';
import { Component, computed, inject, signal } from '@angular/core';
import { takeUntilDestroyed, toSignal } from '@angular/core/rxjs-interop';
import { ActivatedRoute, Router } from '@angular/router';
import {
  ApiError,
  AuditClient,
  CartStore,
  generalMessage,
  OrdersClient,
  Permissions,
  ProductOut,
  Store,
} from '@orderflow/api';
import { Live } from '@orderflow/live';
import {
  Badge,
  Barcode,
  Dialog,
  Icon,
  IconName,
  ProductPhoto,
  StateMessage,
  Toasts,
} from '@orderflow/ui';
import { firstValueFrom } from 'rxjs';

type Level = 'ok' | 'warn' | 'bad';
type Filter = 'all' | 'warn' | 'bad';

type Facet = 'categoria' | 'marca';

const FACETS: readonly { id: Facet; label: string }[] = [
  { id: 'categoria', label: 'Categoría' },
  { id: 'marca', label: 'Marca' },
];
const NOTHING: Readonly<Record<Facet, readonly string[]>> = { categoria: [], marca: [] };

const LEVELS: Readonly<Record<Level, { label: string; icon: IconName }>> = {
  ok: { label: 'Con stock', icon: 'check' },
  warn: { label: 'Pocas unidades', icon: 'alert' },
  bad: { label: 'Sin stock', icon: 'cross' },
};

/** Ficha del producto: la descripción es un atributo más del catálogo flexible. */
interface Details {
  readonly categoria: string;
  readonly marca: string;
  readonly description: string;
  readonly attributes: readonly { readonly name: string; readonly value: string }[];
}

@Component({
  selector: 'of-catalog-page',
  imports: [Badge, Barcode, Dialog, Icon, NgTemplateOutlet, ProductPhoto, StateMessage],
  templateUrl: './catalog-page.html',
  styleUrl: './catalog-page.css',
})
export class CatalogPage {
  private readonly orders = inject(OrdersClient);
  private readonly audit = inject(AuditClient);
  private readonly cart = inject(CartStore);
  private readonly toasts = inject(Toasts);
  private readonly router = inject(Router);
  protected readonly store = inject(Store);
  protected readonly permissions = inject(Permissions);
  private readonly params = toSignal(inject(ActivatedRoute).queryParamMap);

  private readonly products = signal<readonly ProductOut[] | null>(null);
  private readonly attributes = signal<ReadonlyMap<string, Details> | null>(null);
  protected readonly noAttributes = signal(false);
  protected readonly failure = signal<string | null>(null);
  protected readonly filter = signal<Filter>('all');
  protected readonly adding = signal<string | null>(null);

  protected readonly query = computed(() => this.params()?.get('q') ?? '');
  protected readonly items = computed(
    () =>
      this.products()?.map((product) => {
        const level: Level =
          product.available === 0
            ? 'bad'
            : product.available <= this.store.lowStock()
              ? 'warn'
              : 'ok';
        return {
          ...product,
          level,
          ...LEVELS[level],
          categoria: this.attributes()?.get(product.sku)?.categoria ?? '',
          marca: this.attributes()?.get(product.sku)?.marca ?? '',
          description: this.attributes()?.get(product.sku)?.description ?? '',
          attributes: this.attributes()?.get(product.sku)?.attributes ?? [],
        };
      }) ?? null,
  );
  protected readonly low = computed(() => this.withLevel('warn'));
  protected readonly out = computed(() => this.withLevel('bad'));
  /** Lo que hay que atender primero: lo que está por agotarse o, si no, lo ya agotado. */
  protected readonly urgent = computed(() => {
    const byAvailable = [...this.low()].sort((one, other) => one.available - other.available);
    return byAvailable[0] ?? this.out()[0];
  });
  protected readonly totals = computed(() => {
    const sum = (field: 'available' | 'reserved' | 'on_hand') =>
      (this.products() ?? []).reduce((total, product) => total + product[field], 0);
    return { available: sum('available'), reserved: sum('reserved'), onHand: sum('on_hand') };
  });
  protected readonly filters = computed(() => [
    { id: 'all' as const, label: 'Todos', count: this.items()?.length ?? 0 },
    { id: 'warn' as const, label: 'Pocas unidades', count: this.low().length },
    { id: 'bad' as const, label: 'Sin stock', count: this.out().length },
  ]);
  /** Categorías y marcas elegidas. Sin ninguna elegida, se muestran todas. */
  protected readonly chosen = signal<Readonly<Record<Facet, readonly string[]>>>(NOTHING);
  protected readonly minPrice = signal<number | null>(null);
  protected readonly maxPrice = signal<number | null>(null);
  protected readonly filtersOpen = signal(false);
  /** Salen de los productos cargados: un catálogo sin marcas no muestra ese filtro. */
  protected readonly facets = computed(() =>
    FACETS.map(({ id, label }) => {
      const counts = new Map<string, number>();
      for (const item of this.items() ?? []) {
        if (item[id]) counts.set(item[id], (counts.get(item[id]) ?? 0) + 1);
      }
      const options = [...counts].sort(([one], [other]) => one.localeCompare(other, 'es'));
      return { id, label, options };
    }).filter(({ options }) => options.length > 0),
  );
  protected readonly active = computed(
    () =>
      this.chosen().categoria.length +
      this.chosen().marca.length +
      Number(this.filter() !== 'all') +
      Number(this.minPrice() !== null || this.maxPrice() !== null),
  );
  protected readonly shown = computed(() => {
    const words = plain(this.query());
    return (this.items() ?? []).filter(
      (item) =>
        (this.filter() === 'all' || item.level === this.filter()) &&
        this.matches('categoria', item.categoria) &&
        this.matches('marca', item.marca) &&
        Number(item.price) >= (this.minPrice() ?? 0) &&
        Number(item.price) <= (this.maxPrice() ?? Infinity) &&
        plain(`${item.name} ${item.sku}`).includes(words),
    );
  });

  private readonly openSku = signal<string | null>(null);
  /** Producto abierto, siempre con su stock al día. */
  protected readonly opened = computed(() =>
    this.items()?.find(({ sku }) => sku === this.openSku()),
  );

  protected readonly adjusting = signal<ProductOut | null>(null);
  protected readonly change = signal(0);
  protected readonly adjustError = signal<string | null>(null);

  constructor() {
    void this.load();
    void this.loadAttributes();
    inject(Live)
      .stock()
      .pipe(takeUntilDestroyed())
      .subscribe(() => void this.load());
  }

  protected async load(): Promise<void> {
    try {
      this.products.set(await firstValueFrom(this.orders.listProducts()));
      this.failure.set(null);
    } catch (error) {
      if (this.products() === null) this.failure.set(message(error));
    }
  }

  protected async loadAttributes(): Promise<void> {
    const found = new Map<string, Details>();
    try {
      let after: string | undefined;
      do {
        const page = await firstValueFrom(this.audit.listProducts({ limit: 100, after }));
        for (const { sku, attributes } of page.products) {
          const { descripcion, categoria, marca, ...rest } = attributes;
          found.set(sku, {
            categoria: typeof categoria === 'string' ? categoria : '',
            marca: typeof marca === 'string' ? marca : '',
            description: typeof descripcion === 'string' ? descripcion : '',
            attributes: Object.entries(rest).map(([name, value]) => ({
              name: name.charAt(0).toUpperCase() + name.slice(1).replaceAll('_', ' '),
              value: Array.isArray(value) ? value.join(', ') : String(value),
            })),
          });
        }
        after = page.next_after ?? undefined;
      } while (after !== undefined);
      this.attributes.set(found);
      this.noAttributes.set(false);
    } catch {
      this.noAttributes.set(true);
    }
  }

  protected async add(product: ProductOut): Promise<void> {
    this.adding.set(product.sku);
    try {
      await this.cart.add(product.sku);
      this.toasts.show(`${product.name} está en el carrito`);
    } finally {
      this.adding.set(null);
    }
  }

  protected openAdjust(product: ProductOut): void {
    this.openSku.set(null);
    this.change.set(0);
    this.adjustError.set(null);
    this.adjusting.set(product);
  }

  protected async adjust(product: ProductOut): Promise<void> {
    try {
      const body = { change: this.change() };
      await firstValueFrom(this.orders.adjustStock({ sku: product.sku, body }));
      this.adjusting.set(null);
      this.toasts.show('Stock ajustado');
      await this.load();
    } catch (error) {
      this.adjustError.set(
        error instanceof ApiError && error.code === 'InsufficientStockError'
          ? 'No puedes retirar más unidades de las disponibles; el resto está reservado por órdenes'
          : message(error),
      );
    }
  }

  protected show(sku: string | null): void {
    this.openSku.set(sku);
  }

  protected choose(facet: Facet, option: string): void {
    this.chosen.update((chosen) => ({
      ...chosen,
      [facet]: chosen[facet].includes(option)
        ? chosen[facet].filter((other) => other !== option)
        : [...chosen[facet], option],
    }));
  }

  protected clearFilters(): void {
    this.chosen.set(NOTHING);
    this.minPrice.set(null);
    this.maxPrice.set(null);
    this.filter.set('all');
  }

  /** Un precio vacío no limita. */
  protected price(text: string): number | null {
    return text === '' ? null : Number(text);
  }

  private matches(facet: Facet, value: string): boolean {
    const chosen = this.chosen()[facet];
    return chosen.length === 0 || chosen.includes(value);
  }

  protected clearSearch(): void {
    void this.router.navigate(['/catalogo']);
  }

  private withLevel(level: Level) {
    return (this.items() ?? []).filter((item) => item.level === level);
  }
}

function plain(text: string): string {
  return text
    .normalize('NFD')
    .replace(/\p{Diacritic}/gu, '')
    .toLowerCase()
    .trim();
}

function message(error: unknown): string {
  if (error instanceof ApiError) return generalMessage(error);
  throw error;
}
