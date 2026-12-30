import { Component, computed, inject, input } from '@angular/core';
import { Permissions } from '@orderflow/api';
import { StateMessage } from '@orderflow/ui';
import { OrderSearch } from './order-search';
import { OrderTimeline } from './order-timeline';

/** La auditoría (docs/ui-spec.md §5.6): el buscador o, con una orden en la dirección, su línea de tiempo. */
@Component({
  selector: 'of-timeline-page',
  imports: [OrderSearch, OrderTimeline, StateMessage],
  template: `
    @if (!allowed) {
      <of-state-message heading="Auditoría" message="Tu cuenta no puede ver la auditoría." />
    } @else {
      @for (id of shown(); track id) {
        <of-order-timeline [orderId]="id" />
      } @empty {
        <of-order-search />
      }
    }
  `,
})
export class TimelinePage {
  /** Número de orden de `/ordenes/:id/auditoria`. En `/auditoria` no hay orden elegida. */
  readonly id = input<string>();

  protected readonly allowed = inject(Permissions).can('orders:read_timeline');
  /** En una lista de una sola orden: así, al pasar a otra, su línea de tiempo se crea de nuevo. */
  protected readonly shown = computed(() => {
    const id = this.id();
    return id === undefined ? [] : [id];
  });
}
