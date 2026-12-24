import { provideHttpClient, withInterceptors } from '@angular/common/http';
import { EnvironmentProviders, InjectionToken, makeEnvironmentProviders } from '@angular/core';
import { apiErrorInterceptor, idempotencyKeyInterceptor } from './interceptors';

/** Dirección de cada API, sin barra final. Cambia por entorno sin recompilar el panel. */
export interface ApiConfig {
  readonly ordersUrl: string;
  readonly auditUrl: string;
}

export const API_CONFIG = new InjectionToken<ApiConfig>('API_CONFIG');

/** Registra HttpClient con los interceptores del panel y las direcciones de las dos APIs. */
export function provideApi(config: ApiConfig): EnvironmentProviders {
  return makeEnvironmentProviders([
    { provide: API_CONFIG, useValue: config },
    provideHttpClient(withInterceptors([apiErrorInterceptor, idempotencyKeyInterceptor])),
  ]);
}
