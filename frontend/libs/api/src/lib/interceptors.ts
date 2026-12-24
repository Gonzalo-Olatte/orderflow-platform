import {
  HttpContextToken,
  HttpErrorResponse,
  HttpHandlerFn,
  HttpInterceptorFn,
  HttpRequest,
} from '@angular/common/http';
import { catchError, throwError } from 'rxjs';
import { ApiError } from './api-error';

/** Clave de la petición, para los endpoints que piden `Idempotency-Key`. */
export const IDEMPOTENCY_KEY = new HttpContextToken<string | null>(() => null);

export const idempotencyKeyInterceptor: HttpInterceptorFn = (
  request: HttpRequest<unknown>,
  next: HttpHandlerFn,
) => {
  const key = request.context.get(IDEMPOTENCY_KEY);
  return next(key === null ? request : request.clone({ setHeaders: { 'Idempotency-Key': key } }));
};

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
