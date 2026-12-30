import { Component, computed, input, output, signal } from '@angular/core';

/**
 * Mensaje que ocupa el lugar de una vista: vacía o con error, con una ilustración y una acción
 * opcionales. La ilustración es un adorno: si no carga, no se muestra.
 */
@Component({
  selector: 'of-state-message',
  template: `
    <h1>{{ heading() }}</h1>
    @if (visible(); as image) {
      <img [src]="image" alt="" width="200" height="150" (error)="broken.set(image)" />
    }
    <p>{{ message() }}</p>
    @if (actionLabel(); as label) {
      <button type="button" class="primary" (click)="action.emit()">{{ label }}</button>
    }
  `,
  styles: `
    :host {
      display: block;
      padding: 3rem 1rem;
      text-align: center;
    }

    img {
      display: block;
      margin: 1.25rem auto 0;
      object-fit: contain;
    }

    p {
      margin: 0.75rem 0 1.25rem;
      color: var(--muted);
    }
  `,
})
export class StateMessage {
  readonly heading = input.required<string>();
  readonly message = input.required<string>();
  readonly image = input<string>();
  readonly actionLabel = input<string>();
  readonly action = output();
  protected readonly broken = signal<string | null>(null);
  protected readonly visible = computed(() =>
    this.image() === this.broken() ? undefined : this.image(),
  );
}
