import { Component, computed, inject, input, model } from '@angular/core';
import { Store } from '@orderflow/api';
import { CatalogItem } from './catalog-item';
import { Availability, Facet, Filters, hasAvailability, PriceLimit } from './filters';

const AVAILABILITIES: readonly { id: Availability; label: string }[] = [
  { id: 'all', label: 'Todos' },
  { id: 'available', label: 'Disponibles' },
  { id: 'warn', label: 'Pocas unidades' },
  { id: 'bad', label: 'Sin stock' },
];
const FACETS: readonly { id: Facet; label: string }[] = [
  { id: 'categoria', label: 'Categoría' },
  { id: 'marca', label: 'Marca' },
];

/** Los filtros del catálogo. Las opciones salen de los productos cargados. */
@Component({
  selector: 'of-catalog-filters',
  host: { class: 'card', role: 'region', 'aria-label': 'Filtros' },
  templateUrl: './catalog-filters.html',
  styleUrl: './catalog-filters.css',
})
export class CatalogFilters {
  private readonly store = inject(Store);
  readonly items = input.required<readonly CatalogItem[]>();
  readonly filters = model.required<Filters>();

  protected readonly availabilities = computed(() =>
    AVAILABILITIES.map((option) => ({
      ...option,
      count: this.items().filter((item) => hasAvailability(item, option.id)).length,
    })),
  );
  /** Si ningún producto tiene marca, ese filtro no aparece; lo mismo con la categoría. */
  protected readonly facets = computed(() =>
    FACETS.map(({ id, label }) => {
      const counts = new Map<string, number>();
      for (const { [id]: option } of this.items()) {
        if (option) counts.set(option, (counts.get(option) ?? 0) + 1);
      }
      const options = [...counts]
        .map(([name, count]) => ({ name, count }))
        .sort((one, other) => one.name.localeCompare(other.name, 'es'));
      return { id, label, options };
    }).filter(({ options }) => options.length > 0),
  );

  protected set(change: Partial<Filters>): void {
    this.filters.update((filters) => ({ ...filters, ...change }));
  }

  protected toggle(facet: Facet, option: string): void {
    const chosen = this.filters()[facet];
    this.set({
      [facet]: chosen.includes(option)
        ? chosen.filter((other) => other !== option)
        : [...chosen, option],
    });
  }

  protected price(text: string): PriceLimit {
    return { text, amount: this.store.amount(text) };
  }
}
