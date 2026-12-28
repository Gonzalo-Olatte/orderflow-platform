import { Icon } from './icon';
import { Component, computed, DOCUMENT, effect, inject, Injectable, signal } from '@angular/core';

const DARK_KEY = 'orderflow.dark';

/**
 * Modo claro u oscuro. Manda lo que eligió la persona en este navegador; si no eligió, lo que
 * definió la tienda, y si la tienda dice `system`, lo que prefiera su equipo.
 */
@Injectable({ providedIn: 'root' })
export class Scheme {
  private readonly choice = signal(savedChoice());
  private readonly storeDefault = signal<'light' | 'dark' | 'system'>('system');
  private readonly system = matchMedia('(prefers-color-scheme: dark)');
  private readonly systemIsDark = signal(this.system.matches);

  readonly dark = computed(() => {
    const choice = this.choice();
    if (choice !== null) return choice === 'true';
    return this.storeDefault() === 'system' ? this.systemIsDark() : this.storeDefault() === 'dark';
  });

  constructor() {
    this.system.addEventListener('change', ({ matches }) => {
      this.systemIsDark.set(matches);
    });
    const root = inject(DOCUMENT).documentElement;
    effect(() => {
      root.dataset['scheme'] = this.dark() ? 'dark' : 'light';
    });
  }

  defaultTo(scheme: 'light' | 'dark' | 'system'): void {
    this.storeDefault.set(scheme);
  }

  use(dark: boolean): void {
    this.choice.set(String(dark));
    try {
      localStorage.setItem(DARK_KEY, String(dark));
    } catch {
      // Sin almacenamiento, la elección dura hasta recargar.
    }
  }
}

/** Un navegador con el almacenamiento bloqueado lanza un error al leerlo: vale como "sin elección". */
function savedChoice(): string | null {
  try {
    return localStorage.getItem(DARK_KEY);
  } catch {
    return null;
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
      background: var(--text);
      color: var(--card);
    }
  `,
})
export class SchemeSwitch {
  protected readonly scheme = inject(Scheme);
}
