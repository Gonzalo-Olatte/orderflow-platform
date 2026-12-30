import { HttpErrorResponse } from '@angular/common/http';

/** Error de una API, con el cuerpo `{error, detail}` que envían los dos servicios. */
export class ApiError extends Error {
  override readonly name = 'ApiError';
  /** Segundos que la API pide esperar antes de repetir (`Retry-After`), o `null` si no lo pide. */
  readonly retryAfter: number | null;

  constructor(
    /** Código HTTP, o 0 si no hubo respuesta (sin red o tiempo agotado). */
    readonly status: number,
    /** Campo `error`, o `null` si la respuesta no lo trae. */
    readonly code: string | null,
    /** Campo `detail`. Solo se muestra donde docs/ui-spec.md §8 lo indica. */
    readonly detail: string | null,
    /** Cuerpo completo, para los errores que traen más campos. */
    readonly body: unknown,
    { retryAfter = null, ...options }: ErrorOptions & { retryAfter?: number | null } = {},
  ) {
    super(`HTTP ${String(status)}${code ? ` ${code}` : ''}`, options);
    this.retryAfter = retryAfter;
  }

  static from(response: HttpErrorResponse): ApiError {
    const body: unknown = response.error;
    return new ApiError(
      response.status,
      textField(body, 'error'),
      textField(body, 'detail'),
      body,
      { cause: response, retryAfter: seconds(response.headers.get('Retry-After')) },
    );
  }
}

/** Mensaje para el usuario cuando la pantalla no define uno propio (docs/ui-spec.md §8). */
export function generalMessage(error: ApiError): string {
  if (error.status === 0) {
    return 'No hay conexión con el servidor';
  }
  if (error.code === 'InvalidRequestError') {
    return 'Revisa los datos ingresados';
  }
  if (error.code === 'ServiceUnavailable') {
    return 'La tienda todavía no está disponible.';
  }
  return 'No pudimos completar la operación. Intenta de nuevo en unos segundos.';
}

function textField(body: unknown, field: string): string | null {
  if (typeof body !== 'object' || body === null) {
    return null;
  }
  const value = (body as Record<string, unknown>)[field];
  return typeof value === 'string' ? value : null;
}

/** La cabecera también admite una fecha, que las APIs de OrderFlow no usan: vale como ausente. */
function seconds(header: string | null): number | null {
  return header !== null && /^\d+$/.test(header) ? Number(header) : null;
}
