import { Injectable } from '@angular/core';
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
  /** Siempre sí hasta que exista el inicio de sesión (4.11). */
  can(_permission: Permission): boolean {
    return true;
  }
}
