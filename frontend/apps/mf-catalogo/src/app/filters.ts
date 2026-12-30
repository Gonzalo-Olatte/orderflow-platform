import { CatalogItem, Level } from './catalog-item';

export type Facet = 'categoria' | 'marca';
export type Availability = 'all' | 'available' | 'warn' | 'bad';

export interface Filters {
  readonly availability: Availability;
  /** Elegidas en cada grupo; sin ninguna, pasan todas. */
  readonly categoria: readonly string[];
  readonly marca: readonly string[];
  /** `null` no limita. */
  readonly minPrice: number | null;
  readonly maxPrice: number | null;
}

export const NO_FILTERS: Filters = {
  availability: 'all',
  categoria: [],
  marca: [],
  minPrice: null,
  maxPrice: null,
};

/** Cuántos filtros hay puestos; el rango de precio cuenta como uno. */
export function countFilters(filters: Filters): number {
  return (
    Number(filters.availability !== 'all') +
    filters.categoria.length +
    filters.marca.length +
    Number(filters.minPrice !== null || filters.maxPrice !== null)
  );
}

export function hasAvailability(item: CatalogItem, availability: Availability): boolean {
  if (availability === 'all') return true;
  return availability === 'available' ? item.available > 0 : item.level === availability;
}

export function passes(item: CatalogItem, filters: Filters): boolean {
  const price = Number(item.price);
  return (
    hasAvailability(item, filters.availability) &&
    chosen(filters.categoria, item.categoria) &&
    chosen(filters.marca, item.marca) &&
    price >= (filters.minPrice ?? 0) &&
    price <= (filters.maxPrice ?? Infinity)
  );
}

/** Busca cada palabra en el nombre o el SKU, sin distinguir mayúsculas ni tildes. */
export function matches(item: CatalogItem, query: string): boolean {
  const text = plain(`${item.name} ${item.sku}`);
  return plain(query)
    .split(/\s+/)
    .every((word) => text.includes(word));
}

const URGENCY: Readonly<Record<Level, number>> = { bad: 0, warn: 1, ok: 2 };

/** Primero lo agotado, después lo que tiene pocas unidades; dentro de cada grupo, por SKU. */
export function byUrgency(one: CatalogItem, other: CatalogItem): number {
  return URGENCY[one.level] - URGENCY[other.level] || bySku(one, other);
}

export function bySku(one: CatalogItem, other: CatalogItem): number {
  return one.sku < other.sku ? -1 : 1;
}

function chosen(options: readonly string[], value: string): boolean {
  return options.length === 0 || options.includes(value);
}

function plain(text: string): string {
  return text
    .normalize('NFD')
    .replace(/\p{Diacritic}/gu, '')
    .toLowerCase()
    .trim();
}
