import { DOCUMENT, effect, inject, Injectable, signal } from '@angular/core';

export type LookName = 'unidad' | 'guia';

const LOOK_KEY = 'orderflow.look';
const DARK_KEY = 'orderflow.dark';

/** Dirección visual y esquema claro u oscuro. Los colores de cada uno están en styles.css. */
@Injectable({ providedIn: 'root' })
export class Look {
  readonly name = signal<LookName>(localStorage.getItem(LOOK_KEY) === 'guia' ? 'guia' : 'unidad');
  readonly dark = signal(localStorage.getItem(DARK_KEY) === 'true');

  constructor() {
    const root = inject(DOCUMENT).documentElement;
    effect(() => {
      root.dataset['look'] = this.name();
      root.dataset['scheme'] = this.dark() ? 'dark' : 'light';
      localStorage.setItem(LOOK_KEY, this.name());
      localStorage.setItem(DARK_KEY, String(this.dark()));
    });
  }
}
