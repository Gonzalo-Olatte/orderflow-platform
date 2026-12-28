import { Component, inject, Injectable, signal } from '@angular/core';

export interface Toast {
  readonly id: number;
  readonly text: string;
}

/** Tiempo que un aviso permanece visible. */
export const TOAST_DURATION_MS = 5_000;

/** Avisos breves del panel. Hay una sola lista para el shell y todos los remotos. */
@Injectable({ providedIn: 'root' })
export class Toasts {
  private readonly list = signal<readonly Toast[]>([]);
  private nextId = 1;

  readonly visible = this.list.asReadonly();

  /** Muestra el aviso. Si ya hay uno visible con el mismo texto, no lo repite. */
  show(text: string): void {
    if (this.list().some((toast) => toast.text === text)) {
      return;
    }
    const id = this.nextId++;
    this.list.update((toasts) => [...toasts, { id, text }]);
    setTimeout(() => {
      this.list.update((toasts) => toasts.filter((toast) => toast.id !== id));
    }, TOAST_DURATION_MS);
  }
}

/** Zona donde aparecen los avisos. La monta el shell una sola vez. */
@Component({
  selector: 'of-toast-outlet',
  host: { role: 'status', 'aria-live': 'polite' },
  template: `
    @for (toast of toasts.visible(); track toast.id) {
      <p>{{ toast.text }}</p>
    }
  `,
  styles: `
    :host {
      position: fixed;
      z-index: 20;
      right: 1rem;
      bottom: 5.5rem;
      max-width: min(24rem, calc(100vw - 2rem));
    }

    p {
      margin: 0.5rem 0 0;
      padding: 0.75rem 1rem;
      border-radius: var(--radius);
      font-weight: 600;
      background: var(--text);
      color: var(--card);
    }
  `,
})
export class ToastOutlet {
  protected readonly toasts = inject(Toasts);
}
