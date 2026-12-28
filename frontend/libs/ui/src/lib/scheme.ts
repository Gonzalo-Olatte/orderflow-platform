import { Icon } from './icon';
import { Component, DOCUMENT, effect, inject, Injectable, signal } from '@angular/core';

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

  use(dark: boolean): void {
    this.isDark.set(dark);
    localStorage.setItem(DARK_KEY, String(dark));
  }
}

/** Las dos opciones a la vista, con la activa marcada: se sabe en cuál se está sin probar. */
@Component({
  selector: 'of-scheme-switch',
  imports: [Icon],
  host: { role: 'group', 'aria-label': 'Modo de pantalla' },
  template: `
    <button type="button" [attr.aria-pressed]="!scheme.dark()" (click)="scheme.use(false)">
      <of-icon name="sun" [size]="16" /> Claro
    </button>
    <button type="button" [attr.aria-pressed]="scheme.dark()" (click)="scheme.use(true)">
      <of-icon name="moon" [size]="16" /> Oscuro
    </button>
  `,
  styles: `
    :host {
      display: inline-flex;
      padding: 3px;
      border: 1.5px solid currentColor;
      border-radius: 9px;
    }

    button {
      display: flex;
      flex: 1;
      align-items: center;
      justify-content: center;
      gap: 6px;
      min-height: 40px;
      padding: 0 12px;
      background: transparent;
      color: inherit;
      font-size: 13px;
    }

    [aria-pressed='true'] {
      background: var(--switch-on, var(--text));
      color: var(--switch-text, var(--card));
    }
  `,
})
export class SchemeSwitch {
  protected readonly scheme = inject(Scheme);
}
