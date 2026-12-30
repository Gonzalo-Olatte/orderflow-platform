import { Component, input, output } from '@angular/core';
import { Badge, Tone } from './badge';
import { Barcode } from './barcode';
import { IconName } from './icon';
import { ProductImage, ProductPhoto } from './product-photo';

/**
 * Un producto como etiqueta de bodega: foto, precio, código de barras y, bajo la línea de corte, su
 * stock. Toda la tarjeta lo abre; el nombre es el botón que lee un lector de pantalla. Los botones de
 * cada vista van dentro de la etiqueta.
 */
@Component({
  selector: 'of-product-card',
  imports: [Badge, Barcode, ProductPhoto],
  host: { class: 'card', '[class.changed]': 'changed()' },
  template: `
    <div class="photo">
      <of-product-photo [name]="name()" [image]="image()" />
      <of-badge [tone]="tone()" [icon]="icon()">{{ status() }}</of-badge>
    </div>
    <div class="body">
      <div class="between">
        <h2>
          <button type="button" class="open" (click)="opened.emit()">{{ name() }}</button>
        </h2>
        <b class="price" [class.changed]="priceChanged()">{{ price() }}</b>
      </div>
      <ul>
        @for (tag of tags(); track tag) {
          <li>{{ tag }}</li>
        }
      </ul>
      <of-barcode [value]="sku()" />
      <p class="count cut">
        <strong class="figure">{{ available() }}</strong>&ngsp;
        <span class="muted small">{{ availableNote() }}</span>
      </p>
      <div class="actions"><ng-content /></div>
    </div>
  `,
  styleUrl: './product-card.css',
})
export class ProductCard {
  readonly name = input.required<string>();
  readonly sku = input.required<string>();
  /** Precio ya escrito con la moneda de la tienda. */
  readonly price = input.required<string>();
  readonly available = input.required<number>();
  /** Lo que acompaña a la cantidad, por ejemplo "libres, 3 apartadas". */
  readonly availableNote = input.required<string>();
  readonly status = input.required<string>();
  readonly tone = input.required<Tone>();
  readonly icon = input<IconName>();
  /** Sin imagen se muestra la genérica. */
  readonly image = input<ProductImage | null>(null);
  readonly tags = input<readonly string[]>([]);
  /** Resalta la cantidad, porque acaba de cambiar. */
  readonly changed = input(false);
  /** Resalta el precio, porque acaba de cambiar. */
  readonly priceChanged = input(false);
  readonly opened = output();
}
