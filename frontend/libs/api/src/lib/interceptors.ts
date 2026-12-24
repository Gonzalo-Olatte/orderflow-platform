import {
  HttpErrorResponse,
  HttpHandlerFn,
  HttpInterceptorFn,
  HttpRequest,
} from '@angular/common/http';
import { catchError, throwError } from 'rxjs';
import { ApiError } from './api-error';

/** Tiempo máximo de espera de una respuesta (docs/ui-spec.md §7.1). */
export const REQUEST_TIMEOUT_MS = 15_000;

/** Ninguna petición espera sin límite: al agotarse llega un `ApiError` con estado 0. */
export const timeoutInterceptor: HttpInterceptorFn = (
  request: HttpRequest<unknown>,
  next: HttpHandlerFn,
) => next(request.clone({ timeout: REQUEST_TIMEOUT_MS }));

/** Convierte toda respuesta de error en un `ApiError`. */
export const apiErrorInterceptor: HttpInterceptorFn = (
  request: HttpRequest<unknown>,
  next: HttpHandlerFn,
) =>
  next(request).pipe(
    catchError((error: unknown) =>
      throwError(() => (error instanceof HttpErrorResponse ? ApiError.from(error) : error)),
    ),
  );
