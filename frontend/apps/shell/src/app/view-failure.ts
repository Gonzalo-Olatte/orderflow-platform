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
  private needsReload = false;
  private justFailed = false;

  handle(event: NavigationError): RedirectCommand {
    console.error(event.error);
    // El navegador recuerda un módulo que no pudo descargar: solo lo pide de nuevo al recargar.
    this.needsReload = !(event.error instanceof RemoteUnreachableError);
    this.justFailed = true;
    return new RedirectCommand(this.router.parseUrl(`/${VIEW_ERROR_PATH}`), {
      browserUrl: event.url,
    });
  }

  /** Indica si la navegación en curso viene de una falla, una sola vez por falla. */
  takeFailure(): boolean {
    const failed = this.justFailed;
    this.justFailed = false;
    return failed;
  }

  retry(): void {
    if (this.needsReload) {
      this.page.reload();
    } else {
      void this.router.navigateByUrl(this.location.path(true));
    }
  }
}

/**
 * El navegador guarda la página de error en su historial. Al volver atrás o recargar no se muestra
 * ese error viejo: se abre de nuevo la vista que está en la barra.
 */
export const onlyAfterFailure: CanActivateFn = () => {
  if (inject(ViewFailure).takeFailure()) {
    return true;
  }
  const requested = inject(Location).path(true);
  return inject(Router).parseUrl(requested.startsWith(`/${VIEW_ERROR_PATH}`) ? '/' : requested);
};
