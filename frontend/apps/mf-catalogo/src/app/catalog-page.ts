import { Component } from '@angular/core';
import { StateMessage } from '@orderflow/ui';

@Component({
  selector: 'of-catalog-page',
  imports: [StateMessage],
  template: `<of-state-message
    heading="Catálogo y stock"
    message="Esta vista está en construcción."
  />`,
})
export class CatalogPage {}
