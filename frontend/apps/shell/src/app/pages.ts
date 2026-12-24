import { Component, inject } from '@angular/core';
import { Router } from '@angular/router';
import { StateMessage } from '@orderflow/ui';
import { ViewFailure } from './view-failure';

@Component({
  selector: 'of-view-error-page',
  imports: [StateMessage],
  template: `
    <of-state-message
      heading="No pudimos abrir esta vista"
      message="El resto del panel sigue funcionando."
      actionLabel="Reintentar"
      (action)="failure.retry()"
    />
  `,
})
export class ViewErrorPage {
  protected readonly failure = inject(ViewFailure);
}

@Component({
  selector: 'of-not-found-page',
  imports: [StateMessage],
  template: `
    <of-state-message
      heading="No encontramos esta página"
      message="Revisa la dirección o vuelve al catálogo."
      actionLabel="Ir al catálogo"
      (action)="goToCatalog()"
    />
  `,
})
export class NotFoundPage {
  private readonly router = inject(Router);

  protected goToCatalog(): void {
    void this.router.navigateByUrl('/catalogo');
  }
}
