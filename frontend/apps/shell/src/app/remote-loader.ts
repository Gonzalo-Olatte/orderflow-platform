import type { NativeFederationResult } from '@angular-architects/native-federation';
import { HttpClient } from '@angular/common/http';
import { inject, Injectable, InjectionToken } from '@angular/core';
import type { Route, Routes } from '@angular/router';
import { firstValueFrom, from, isObservable, Observable, timeout } from 'rxjs';

export type RemoteName = 'mf-catalogo' | 'mf-carrito' | 'mf-ordenes' | 'mf-auditoria';

export type Federation = Pick<NativeFederationResult, 'initRemoteEntry' | 'loadRemoteModule'>;

export const FEDERATION = new InjectionToken<Federation>('FEDERATION');

/** Tiempo máximo de cada paso al cargar un remoto, para no esperar sin fin a uno que no responde. */
export const REMOTE_TIMEOUT_MS = 10_000;

/** El remoto no se pudo ni registrar: basta con volver a intentarlo, sin recargar la página. */
export class RemoteUnreachableError extends Error {
  override readonly name = 'RemoteUnreachableError';

  constructor(remote: RemoteName, cause: unknown) {
    super(`No se pudo contactar a ${remote}`, { cause });
  }
}

/** Carga las rutas de los remotos desde las direcciones de `federation.manifest.json`. */
@Injectable({ providedIn: 'root' })
export class RemoteLoader {
  private readonly federation = inject(FEDERATION);
  private readonly http = inject(HttpClient);

  async routes(remote: RemoteName): Promise<Routes> {
    try {
      await limited(this.register(remote));
    } catch (error) {
      throw new RemoteUnreachableError(remote, error);
    }
    const module = await limited(
      this.federation.loadRemoteModule<{ routes: Routes }>(remote, './routes'),
    );
    return module.routes.map(limitedRoute);
  }

  private async register(remote: RemoteName): Promise<void> {
    const manifest = await firstValueFrom(
      this.http.get<Partial<Record<RemoteName, string>>>('federation.manifest.json'),
    );
    const url = manifest[remote];
    if (url === undefined) {
      throw new Error(`federation.manifest.json no incluye ${remote}`);
    }
    await this.federation.initRemoteEntry(url, remote);
  }
}

function limited<T>(step: Promise<T>): Promise<T> {
  return firstValueFrom(from(step).pipe(timeout(REMOTE_TIMEOUT_MS)));
}

/** El remoto también descarga código al abrir sus rutas: esas descargas tienen el mismo límite. */
function limitedRoute(route: Route): Route {
  const { children, loadChildren, loadComponent } = route;
  return {
    ...route,
    ...(children && { children: children.map(limitedRoute) }),
    ...(loadComponent && { loadComponent: () => limited(settled(loadComponent())) }),
    ...(loadChildren && {
      loadChildren: async () => {
        const loaded = await limited(settled(loadChildren()));
        const routes = 'default' in loaded ? loaded.default : loaded;
        return Array.isArray(routes) ? routes.map(limitedRoute) : routes;
      },
    }),
  };
}

function settled<T>(loaded: T | Promise<T> | Observable<T>): Promise<T> {
  return isObservable(loaded) ? firstValueFrom(loaded) : Promise.resolve(loaded);
}
