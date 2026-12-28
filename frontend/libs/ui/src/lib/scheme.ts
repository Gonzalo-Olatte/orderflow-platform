import { DOCUMENT, effect, inject, Injectable, signal } from '@angular/core';

const DARK_KEY = 'orderflow.dark';

/** Esquema claro u oscuro. Sin una elección guardada, el del sistema. Sus colores: styles.css. */
@Injectable({ providedIn: 'root' })
export class Scheme {
  private readonly saved = localStorage.getItem(DARK_KEY);
  private readonly isDark = signal(
    this.saved === null
      ? matchMedia('(prefers-color-scheme: dark)').matches
      : this.saved === 'true',
  );
  readonly dark = this.isDark.asReadonly();

  constructor() {
    const root = inject(DOCUMENT).documentElement;
    effect(() => {
      root.dataset['scheme'] = this.dark() ? 'dark' : 'light';
    });
  }

  toggle(): void {
    this.isDark.update((dark) => !dark);
    localStorage.setItem(DARK_KEY, String(this.dark()));
  }
}
