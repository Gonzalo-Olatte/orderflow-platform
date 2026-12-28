import { Component, computed, input, signal } from '@angular/core';
import { Icon } from './icon';

/** Foto de un producto; ocupa todo el espacio de su contenedor. Sin foto, o si no carga, muestra un ícono. */
@Component({
  selector: 'of-product-photo',
  imports: [Icon],
  template: `
    @if (visible(); as src) {
      <img [src]="src" [alt]="name()" (error)="failed.set(src)" />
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
  readonly src = input<string | null>(null);
  protected readonly failed = signal<string | null>(null);
  protected readonly visible = computed(() => (this.src() === this.failed() ? null : this.src()));
}
