import { Component, input, output } from '@angular/core';

/** Mensaje que ocupa el lugar de una vista: vacía o con error, con una acción opcional. */
@Component({
  selector: 'of-state-message',
  template: `
    <h1>{{ heading() }}</h1>
    <p>{{ message() }}</p>
    @if (actionLabel(); as label) {
      <button type="button" (click)="action.emit()">{{ label }}</button>
    }
  `,
  styles: `
    :host {
      display: block;
      padding: 3rem 1rem;
      text-align: center;
    }
  `,
})
export class StateMessage {
  readonly heading = input.required<string>();
  readonly message = input.required<string>();
  readonly actionLabel = input<string>();
  readonly action = output();
}
