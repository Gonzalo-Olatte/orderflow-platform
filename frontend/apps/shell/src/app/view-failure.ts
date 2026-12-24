import { Location } from '@angular/common';
import { DOCUMENT, inject, Injectable, InjectionToken } from '@angular/core';
import { CanActivateFn, NavigationError, RedirectCommand, Router } from '@angular/router';
import { RemoteUnreachableError } from './remote-loader';

export const VIEW_ERROR_PATH = 'error-de-vista';

/** Página del navegador, para poder recargarla. */
export const PAGE = new InjectionToken<Pick<Document['location'], 'reload'>>('PAGE', {
  factory: () => inject(DOCUMENT).location,
});

/**
 * Vista que no se pudo abrir. La página de error reemplaza su contenido, pero la barra del navegador
 * conserva la dirección que se pidió: de ahí sale qué volver a intentar.
 */
@Injectable({ providedIn: 'root' })
export class ViewFailure {
  private readonly router = inject(Router);
  private readonly location = inject(Location);
  private readonly page = inject(PAGE);
  private last: 'none' | 'retry' | 'reload' = 'none';

  get happened(): boolean {
    return this.last !== 'none';
  }

  handle(event: NavigationError): RedirectCommand {
    console.error(event.error);
    // El navegador recuerda un módulo que no pudo descargar: solo lo pide de nuevo al recargar.
    this.last = event.error instanceof RemoteUnreachableError ? 'retry' : 'reload';
    return new RedirectCommand(this.router.parseUrl(`/${VIEW_ERROR_PATH}`), {
      browserUrl: event.url,
    });
  }

  retry(): void {
    if (this.last === 'reload') {
      this.page.reload();
    } else {
      void this.router.navigateByUrl(this.location.path());
    }
  }
}

/**
 * Al recargar, Angular recuerda que estaba en la página de error. Como en la página nueva todavía no
 * falló nada, se abre la vista de la barra del navegador.
 */
export const onlyAfterFailure: CanActivateFn = () => {
  if (inject(ViewFailure).happened) {
    return true;
  }
  const requested = inject(Location).path();
  return inject(Router).parseUrl(requested.startsWith(`/${VIEW_ERROR_PATH}`) ? '/' : requested);
};
