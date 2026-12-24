import { Component, computed, input } from '@angular/core';
import { StateMessage } from '@orderflow/ui';

@Component({
  selector: 'of-timeline-page',
  imports: [StateMessage],
  template: `<of-state-message [heading]="heading()" message="Esta vista está en construcción." />`,
})
export class TimelinePage {
  /** Número de orden de `/ordenes/:id/auditoria`. En `/auditoria` no hay orden elegida. */
  readonly id = input<string>();

  protected readonly heading = computed(() => {
    const id = this.id();
    return id === undefined ? 'Auditoría' : `Auditoría de la orden ${id}`;
  });
}
