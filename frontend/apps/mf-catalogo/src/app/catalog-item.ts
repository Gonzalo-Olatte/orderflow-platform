import { CatalogProductOut, ProductImageOut, ProductOut } from '@orderflow/api';
import { IconName } from '@orderflow/ui';

export type Level = 'ok' | 'warn' | 'bad';

export const LEVELS: Readonly<Record<Level, { status: string; icon: IconName }>> = {
  ok: { status: 'Con stock', icon: 'check' },
  warn: { status: 'Pocas unidades', icon: 'alert' },
  bad: { status: 'Sin stock', icon: 'cross' },
};

export interface Attribute {
  readonly name: string;
  readonly value: string;
}

/** Un producto con lo que saben de él las dos APIs. */
export interface CatalogItem extends ProductOut {
  readonly level: Level;
  readonly image: ProductImageOut | null;
  /** Vacías si el producto no las tiene. */
  readonly categoria: string;
  readonly marca: string;
  readonly descripcion: string;
  /** Los demás atributos. */
  readonly attributes: readonly Attribute[];
}

export function catalogItem(
  product: ProductOut,
  details: CatalogProductOut | undefined,
  lowStock: number,
): CatalogItem {
  const own = { categoria: '', marca: '', descripcion: '' };
  const attributes: Attribute[] = [];
  for (const [name, value] of Object.entries(details?.attributes ?? {}) as [string, unknown][]) {
    // El catálogo es flexible: una marca que no es texto se muestra como un atributo más.
    if (Object.hasOwn(own, name) && typeof value === 'string')
      own[name as keyof typeof own] = value;
    else attributes.push({ name: readableName(name), value: readableValue(value) });
  }
  return {
    ...product,
    ...own,
    level: product.available === 0 ? 'bad' : product.available <= lowStock ? 'warn' : 'ok',
    image: details?.image ?? null,
    attributes,
  };
}

/** Hasta tres etiquetas para la tarjeta; si hay más, dos y cuántas faltan. */
export function tagsOf(item: CatalogItem): readonly string[] {
  if (item.attributes.length === 0) {
    return item.categoria || item.marca || item.descripcion ? [] : ['Sin atributos'];
  }
  const tags = item.attributes.map(({ name, value }) => `${name}: ${value}`);
  return tags.length <= 3 ? tags : [...tags.slice(0, 2), `+${String(tags.length - 2)}`];
}

/** `material_exterior` → "Material exterior". */
function readableName(name: string): string {
  return name.charAt(0).toUpperCase() + name.slice(1).replaceAll('_', ' ');
}

function readableValue(value: unknown): string {
  if (typeof value === 'boolean') return value ? 'Sí' : 'No';
  if (typeof value === 'number') return value.toLocaleString('es-CL', { useGrouping: false });
  return Array.isArray(value) ? value.join(', ') : String(value);
}
