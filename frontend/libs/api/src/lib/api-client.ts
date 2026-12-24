import { HttpClient, HttpContext } from '@angular/common/http';
import { inject, Injectable } from '@angular/core';
import { Observable } from 'rxjs';
import { API_CONFIG } from './api-config';
import { IDEMPOTENCY_KEY } from './interceptors';

export interface RequestOptions {
  readonly params?: Readonly<Record<string, string | number | boolean>>;
  /** Clave que identifica el intento; al reintentar se envía la misma. */
  readonly idempotencyKey?: string;
}

type Method = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

/** Tiempo máximo de espera de una respuesta (docs/ui-spec.md §7.1). */
export const REQUEST_TIMEOUT_MS = 15_000;

/** Peticiones JSON a una de las APIs. Los errores llegan como `ApiError`. */
abstract class ApiClient {
  private readonly http = inject(HttpClient);
  protected abstract readonly baseUrl: string;

  /** `path` empieza con `/`; sus partes variables van codificadas por quien llama. */
  request<T>(
    method: Method,
    path: `/${string}`,
    body?: unknown,
    options: RequestOptions = {},
  ): Observable<T> {
    const context = new HttpContext();
    if (options.idempotencyKey !== undefined) {
      context.set(IDEMPOTENCY_KEY, options.idempotencyKey);
    }
    return this.http.request<T>(method, this.baseUrl + path, {
      body,
      params: options.params,
      context,
      timeout: REQUEST_TIMEOUT_MS,
    });
  }
}

/** API de orders-inventory: productos, stock, carritos y órdenes. */
@Injectable({ providedIn: 'root' })
export class OrdersClient extends ApiClient {
  protected override readonly baseUrl = inject(API_CONFIG).ordersUrl;
}

/** API de audit-catalog: línea de tiempo, atributos del catálogo y marca. */
@Injectable({ providedIn: 'root' })
export class AuditClient extends ApiClient {
  protected override readonly baseUrl = inject(API_CONFIG).auditUrl;
}
