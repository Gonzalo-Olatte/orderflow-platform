import { Component, computed, input } from '@angular/core';

export type UnitState = 'free' | 'held' | 'gone';

/**
 * Dibuja cada unidad física: llena si está libre, rayada si está apartada por una orden y vacía si
 * ya salió. Sobre el límite, cada pieza representa varias unidades y se dice cuántas.
 */
@Component({
  selector: 'of-units',
  host: { role: 'img', '[attr.aria-label]': 'label()' },
  template: `
    @for (state of pieces(); track $index) {
      <i [class]="state"></i>
    }
    @if (each() > 1) {
      <small>1 pieza = {{ each() }}</small>
    }
  `,
  styles: `
    :host {
      display: flex;
      flex-wrap: wrap;
      gap: var(--unit-gap, 3px);
    }

    i {
      width: var(--unit, 12px);
      height: var(--unit, 12px);
      border: 1.5px solid currentColor;
      border-radius: 2px;
      transition: background-color 0.5s ease;
    }

    .free {
      background: currentColor;
    }

    .held {
      background: repeating-linear-gradient(-45deg, currentColor 0 1.5px, transparent 1.5px 4.5px);
    }

    .gone {
      border-style: dashed;
      opacity: 0.55;
    }
  `,
})
export class Units {
  readonly free = input(0);
  readonly held = input(0);
  readonly gone = input(0);
  readonly limit = input(80);

  protected readonly each = computed(() =>
    Math.max(1, Math.ceil((this.free() + this.held() + this.gone()) / this.limit())),
  );
  protected readonly pieces = computed(() => {
    const many = (state: UnitState, units: number) =>
      Array<UnitState>(Math.ceil(units / this.each())).fill(state);
    return [
      ...many('free', this.free()),
      ...many('held', this.held()),
      ...many('gone', this.gone()),
    ];
  });
  protected readonly label = computed(() =>
    [
      [this.free(), 'libres'],
      [this.held(), 'apartadas'],
      [this.gone(), 'fuera de la bodega'],
    ]
      .filter(([units]) => units !== 0)
      .map(([units, text]) => `${String(units)} ${String(text)}`)
      .join(', '),
  );
}
