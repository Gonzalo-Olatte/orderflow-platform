import { Injectable, signal } from '@angular/core';
import { Permission } from './permission-names';

export { PERMISSIONS, type Permission } from './permission-names';

/**
 * Responde si la persona puede hacer una acción (docs/ui-spec.md §4.1). Las vistas preguntan por el
 * permiso, nunca por el rol:
 *
 *     @if (permissions.can('stock:adjust')) { <button>Ajustar stock</button> }
 */
@Injectable({ providedIn: 'root' })
export class Permissions {
  private readonly granted = signal<ReadonlySet<Permission> | null>(null);

  /** Siempre sí hasta que exista el inicio de sesión (4.11), salvo que se haya elegido un rol. */
  can(permission: Permission): boolean {
    return this.granted()?.has(permission) ?? true;
  }

  /** Deja solo estos permisos; `null` los permite todos. Hoy lo usa la revisión del diseño. */
  limitTo(permissions: readonly Permission[] | null): void {
    this.granted.set(permissions && new Set(permissions));
  }
}
