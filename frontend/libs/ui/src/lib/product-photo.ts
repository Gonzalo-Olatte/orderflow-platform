import { Component, computed, input, linkedSignal } from '@angular/core';
import { Icon } from './icon';

/** Imagen de un producto, tal como la entrega audit-catalog. */
export interface ProductImage {
  readonly url: string;
  readonly alt: string;
}

/** La sirve el shell. */
export const GENERIC_IMAGE = '/assets/products/generic.webp';

/**
 * Foto de un producto; ocupa todo el espacio de su contenedor. Sin foto, o si no carga, muestra la
 * imagen genérica; si tampoco esa carga, un ícono.
 *
 * Una foto que falló se vuelve a pedir cuando llega otro objeto `image`, aunque traiga la misma
 * dirección. Por eso la vista entrega uno nuevo solo cuando vuelve a leer audit-catalog, y conserva el
 * que tiene al aplicar un cambio de stock: así la imagen no parpadea con cada aviso en vivo.
 */
@Component({
  selector: 'of-product-photo',
  imports: [Icon],
  template: `
    @if (visible(); as photo) {
      <img [src]="photo.url" [alt]="photo.alt" (error)="fail(photo.url)" />
    } @else {
      <of-icon name="catalog" [size]="32" />
    }
  `,
  styles: `
    :host {
      display: flex;
      align-items: center;
      justify-content: center;
      width: 100%;
      height: 100%;
      overflow: hidden;
      background: var(--soft);
      color: var(--muted);
    }

    img {
      display: block;
      width: 100%;
      height: 100%;
      object-fit: cover;
    }
  `,
})
export class ProductPhoto {
  readonly name = input.required<string>();
  readonly image = input<ProductImage | null>(null);
  private readonly failed = linkedSignal<ProductImage | null, readonly string[]>({
    source: this.image,
    computation: () => [],
  });
  protected readonly visible = computed(() =>
    [this.image(), { url: GENERIC_IMAGE, alt: `${this.name()}, sin foto` }].find(
      (photo) => photo && !this.failed().includes(photo.url),
    ),
  );

  protected fail(url: string): void {
    this.failed.update((failed) => [...failed, url]);
  }
}
