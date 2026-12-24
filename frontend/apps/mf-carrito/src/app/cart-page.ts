import { Component } from '@angular/core';
import { StateMessage } from '@orderflow/ui';

@Component({
  selector: 'of-cart-page',
  imports: [StateMessage],
  template: `<of-state-message heading="Carrito" message="Esta vista está en construcción." />`,
})
export class CartPage {}
