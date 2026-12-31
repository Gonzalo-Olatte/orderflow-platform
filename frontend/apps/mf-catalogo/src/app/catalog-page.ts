import {
  afterEveryRender,
  Component,
  computed,
  DOCUMENT,
  ElementRef,
  inject,
  signal,
} from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { ActivatedRoute, Router } from '@angular/router';
import { Permissions, Store } from '@orderflow/api';
import { Icon, ProductCard, StateMessage } from '@orderflow/ui';
import { AddToCart } from './add-to-cart';
import { AdjustStock } from './adjust-stock';
import { CatalogData } from './catalog-data';
import { CatalogFilters } from './catalog-filters';
import { catalogItem, CatalogItem, Level, LEVELS, tagsOf } from './catalog-item';
import { bySku, byUrgency, countFilters, Filters, matches, NO_FILTERS, passes } from './filters';
import { ProductSheet } from './product-sheet';

@Component({
  selector: 'of-catalog-page',
  imports: [AddToCart, AdjustStock, CatalogFilters, Icon, ProductCard, ProductSheet, StateMessage],
  providers: [CatalogData],
  templateUrl: './catalog-page.html',
  styleUrl: './catalog-page.css',
  host: { '(focusin)': 'focusEntered($event)', '(focusout)': 'focusLeft()' },
})
export class CatalogPage {
  private readonly document = inject(DOCUMENT);
  private readonly router = inject(Router);
  private readonly params = toSignal(inject(ActivatedRoute).queryParamMap);
  protected readonly store = inject(Store);
  protected readonly permissions = inject(Permissions);
  protected readonly data = inject(CatalogData);
  protected readonly levels = LEVELS;

  protected readonly seesStock = this.permissions.can('stock:read');
  protected readonly heading = this.seesStock ? 'Catálogo y stock' : 'Catálogo';

  protected readonly items = computed(() => {
    const details = this.data.details();
    const lowStock = this.store.lowStock();
    return (
      this.data
        .products()
        ?.map((product) => catalogItem(product, details?.get(product.sku), lowStock)) ?? null
    );
  });
  protected readonly all = computed(() => this.items() ?? []);

  /** La búsqueda se escribe en la barra superior y llega en la dirección. */
  protected readonly query = computed(() => this.params()?.get('q') ?? '');
  protected readonly filters = signal<Filters>(NO_FILTERS);
  protected readonly filterCount = computed(() => countFilters(this.filters()));
  protected readonly filtersOpen = signal(false);
  protected readonly urgentFirst = signal(false);
  protected readonly shown = computed(() =>
    this.all()
      .filter((item) => passes(item, this.filters()) && matches(item, this.query()))
      .sort(this.urgentFirst() ? byUrgency : bySku),
  );

  protected readonly summary = computed(() => {
    const items = this.all();
    const count = (level: Level) => items.filter((item) => item.level === level).length;
    return {
      available: items.reduce((sum, { available }) => sum + available, 0),
      reserved: items.reduce((sum, { reserved }) => sum + reserved, 0),
      low: count('warn'),
      out: count('bad'),
      // Lo ya agotado no se puede vender: va antes que lo que está por agotarse.
      first: items.filter(({ level }) => level !== 'ok').sort(byUrgency)[0],
    };
  });

  private readonly openSku = signal<string | null>(null);
  private readonly adjustSku = signal<string | null>(null);
  private readonly addSku = signal<string | null>(null);
  protected readonly opened = computed(() => this.find(this.openSku()));
  protected readonly adjusting = computed(() => this.find(this.adjustSku()));
  protected readonly adding = computed(() => this.find(this.addSku()));

  /** Lo que tiene el foco en esta vista; `null` si el usuario lo sacó. */
  private focused: HTMLElement | null = null;

  constructor() {
    const { nativeElement: host } = inject<ElementRef<HTMLElement>>(ElementRef);
    // Dibujar puede quitar el foco sin que el usuario lo mueva: una tarjeta cambió de lugar, o ya no
    // está. Se le devuelve, o pasa al título de la vista en vez de volver al comienzo de la página.
    afterEveryRender(() => {
      if (this.focused === null || this.document.activeElement !== this.document.body) return;
      const title = host.querySelector('h1');
      title?.setAttribute('tabindex', '-1');
      const target = this.focused.isConnected ? this.focused : title;
      target?.focus({ preventScroll: true });
    });
  }

  protected focusEntered(event: FocusEvent): void {
    this.focused = event.target as HTMLElement;
  }

  protected focusLeft(): void {
    // El dibujo recupera el foco antes de llegar aquí; si sigue perdido, fue el usuario.
    queueMicrotask(() => {
      if (this.focused?.isConnected && this.focused !== this.document.activeElement) {
        this.focused = null;
      }
    });
  }

  protected tags(item: CatalogItem): readonly string[] {
    if (this.data.details() !== null) return tagsOf(item);
    return this.data.detailsFailed() ? ['Atributos no disponibles'] : [];
  }

  protected note({ available, reserved }: CatalogItem): string {
    if (!this.seesStock) return available === 1 ? 'disponible' : 'disponibles';
    return `${available === 1 ? 'libre' : 'libres'}, ${String(reserved)} ${reserved === 1 ? 'apartada' : 'apartadas'}`;
  }

  protected open(sku: string | null): void {
    this.openSku.set(sku);
  }

  protected adjust(sku: string | null): void {
    this.openSku.set(null);
    this.adjustSku.set(sku);
  }

  protected add(sku: string | null): void {
    this.openSku.set(null);
    this.addSku.set(sku);
  }

  protected clearFilters(): void {
    this.filters.set(NO_FILTERS);
  }

  protected clearSearch(): void {
    void this.router.navigate([], { queryParams: {} });
  }

  private find(sku: string | null): CatalogItem | undefined {
    return this.all().find((item) => item.sku === sku);
  }
}
