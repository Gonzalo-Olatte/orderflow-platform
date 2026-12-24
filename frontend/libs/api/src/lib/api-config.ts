import { provideHttpClient, withInterceptors } from '@angular/common/http';
import { EnvironmentProviders, makeEnvironmentProviders } from '@angular/core';
import { AuditConfiguration } from './generated/audit/audit-configuration';
import { OrdersConfiguration } from './generated/orders/orders-configuration';
import { apiErrorInterceptor, timeoutInterceptor } from './interceptors';

/** Dirección de cada API, sin barra final. Cambia por entorno sin recompilar el panel. */
export interface ApiConfig {
  readonly ordersUrl: string;
  readonly auditUrl: string;
}

/** Registra HttpClient con los interceptores del panel y las direcciones de las dos APIs. */
export function provideApi(config: ApiConfig): EnvironmentProviders {
  return makeEnvironmentProviders([
    { provide: OrdersConfiguration, useValue: { rootUrl: config.ordersUrl } },
    { provide: AuditConfiguration, useValue: { rootUrl: config.auditUrl } },
    provideHttpClient(withInterceptors([apiErrorInterceptor, timeoutInterceptor])),
  ]);
}
