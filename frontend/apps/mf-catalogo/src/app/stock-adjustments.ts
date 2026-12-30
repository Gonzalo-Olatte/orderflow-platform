import { inject, Injectable, signal } from '@angular/core';
import { ApiError, generalMessage, newIdempotencyKey, OrdersClient } from '@orderflow/api';
import { Toasts } from '@orderflow/ui';
import { firstValueFrom } from 'rxjs';
import { CatalogItem } from './catalog-item';

export const TOO_MANY =
  'No puedes retirar más unidades de las disponibles; el resto está apartado en órdenes';
export const UNKNOWN =
  'No sabemos si el ajuste se guardó. Guárdalo de nuevo: no se aplicará dos veces';

interface Adjustment {
  readonly change: number;
  /** Repetirlo con la misma clave no lo aplica dos veces. */
  readonly key: string;
  /** El producto al enviarlo; `null` si se perdió la respuesta, porque ya puede incluir el ajuste. */
  readonly before: CatalogItem | null;
}

/** Un ajuste enviado cuyo resultado todavía no se conoce. */
export interface OpenAdjustment extends Adjustment {
  /** El envío en curso; `null` si la respuesta se perdió. Entrega el motivo del rechazo, si lo hubo. */
  readonly reply: Promise<string | null> | null;
}

/**
 * Envía los ajustes de stock y recuerda los que no tienen resultado. Vive más que el diálogo y que la
 * vista: cerrarlos y volver a abrirlos no pierde la clave.
 */
@Injectable({ providedIn: 'root' })
export class StockAdjustments {
  private readonly orders = inject(OrdersClient);
  private readonly toasts = inject(Toasts);
  private readonly pending = signal<ReadonlyMap<string, OpenAdjustment>>(new Map());

  /** Por SKU. */
  readonly open = this.pending.asReadonly();

  /**
   * Envía el ajuste. Si el anterior de ese producto no tiene resultado, repite ese, con su cantidad y su
   * clave. Entrega `null` si quedó aplicado o el mensaje para el usuario.
   */
  send(item: CatalogItem, change: number): Promise<string | null> {
    const adjustment: Adjustment = this.pending().get(item.sku) ?? {
      change,
      key: newIdempotencyKey(),
      before: item,
    };
    const reply = this.request(item, adjustment);
    this.track(item.sku, { ...adjustment, reply });
    return reply;
  }

  private async request(
    { sku, name }: CatalogItem,
    { change, key, before }: Adjustment,
  ): Promise<string | null> {
    try {
      const { headers, body } = await firstValueFrom(
        this.orders.adjustStock$Response({ sku, 'Idempotency-Key': key, body: { change } }),
      );
      this.track(sku, null);
      this.toasts.show(
        headers.has('Idempotent-Replayed')
          ? `El ajuste ya estaba guardado y no se repitió: ${name}, ${String(body.on_hand)} en bodega`
          : `Stock ajustado: ${name}`,
      );
      return null;
    } catch (error) {
      const rejection = rejectionMessage(error as ApiError, before !== null);
      this.track(sku, rejection === null ? { change, key, before: null, reply: null } : null);
      return rejection ?? UNKNOWN;
    }
  }

  private track(sku: string, adjustment: OpenAdjustment | null): void {
    this.pending.update((all) => {
      const next = new Map(all);
      if (adjustment === null) next.delete(sku);
      else next.set(sku, adjustment);
      return next;
    });
  }
}

/**
 * Los mensajes de docs/ui-spec.md §8 para un ajuste que el servidor rechazó, o `null` si pudo guardarse.
 *
 * En el primer envío, todo 4xx asegura que nada se guardó, salvo el que avisa que sigue en curso. Al
 * repetirlo solo lo aseguran los rechazos propios del ajuste: un 403, por ejemplo, no dice qué pasó con
 * el envío anterior. Ante cualquier otra respuesta se conserva la clave.
 */
function rejectionMessage(error: ApiError, first: boolean): string | null {
  switch (error.code) {
    case 'InsufficientStockError':
      return TOO_MANY;
    case 'InvalidStockOperationError':
      return 'No se pudo aplicar el ajuste';
    case 'ProductNotFoundError':
      return 'No encontramos el producto';
    case 'InvalidRequestError':
      return generalMessage(error);
    case 'IdempotencyKeyInProgressError':
      return null;
  }
  if (error.status === 422 && error.detail !== null) return error.detail;
  return first && error.status >= 400 && error.status < 500 ? generalMessage(error) : null;
}
