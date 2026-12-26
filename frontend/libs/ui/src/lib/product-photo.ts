import { Component, computed, input } from '@angular/core';
import { Icon } from './icon';

interface Photo {
  readonly file: string;
  /** Encuadre: qué parte de la foto se ve y cuánto se acerca. */
  readonly position?: string;
  readonly zoom?: string;
  readonly origin?: string;
}

/**
 * Provisorio: las fotos van por SKU porque la API todavía no entrega la imagen de cada producto.
 * La 4.2.2 lo reemplaza por la dirección que venga con el producto.
 */
const PHOTOS: Readonly<Record<string, Photo>> = {
  'AND-CHA-001': { file: 'jacket', position: '50% 30%' },
  'AND-BOT-014': { file: 'boots', zoom: '1.9', origin: '48% 56%' },
  'AND-MOC-207': { file: 'pack', position: '50% 40%' },
  'AND-SUE-033': { file: 'wool' },
  'AND-CAR-120': { file: 'tent', zoom: '2', origin: '98% 90%' },
  'AND-GOR-009': { file: 'beanie', zoom: '1.1' },
  'AND-TER-051': { file: 'flask', zoom: '1.1', origin: '60% 60%', position: '50% 60%' },
  'AND-TAZ-018': { file: 'mug', zoom: '1.15', origin: '90% 100%', position: '50% 100%' },
};

/** Foto de un producto; ocupa todo el espacio de su contenedor. */
@Component({
  selector: 'of-product-photo',
  imports: [Icon],
  template: `
    @if (photo(); as photo) {
      <img
        [src]="'/demo/' + photo.file + '.webp'"
        [alt]="name()"
        [style.object-position]="photo.position"
        [style.scale]="photo.zoom"
        [style.transform-origin]="photo.origin"
      />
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
  readonly sku = input.required<string>();
  readonly name = input.required<string>();
  protected readonly photo = computed(() => PHOTOS[this.sku()]);
}
