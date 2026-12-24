import { Component } from '@angular/core';
import { StateMessage } from '@orderflow/ui';

@Component({
  selector: 'of-orders-page',
  imports: [StateMessage],
  template: `<of-state-message heading="Órdenes" message="Esta vista está en construcción." />`,
})
export class OrdersPage {}
