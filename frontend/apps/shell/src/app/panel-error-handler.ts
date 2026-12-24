import { ErrorHandler, inject, Injectable } from '@angular/core';
import { ApiError, generalMessage } from '@orderflow/api';
import { Toasts } from '@orderflow/ui';

/** Registra los errores que nadie capturó, del shell o de un remoto, y avisa sin cerrar la vista. */
@Injectable()
export class PanelErrorHandler implements ErrorHandler {
  private readonly toasts = inject(Toasts);

  handleError(error: unknown): void {
    console.error(error);
    this.toasts.show(
      error instanceof ApiError
        ? generalMessage(error)
        : 'Algo falló en esta vista. El resto del panel sigue funcionando.',
    );
  }
}
