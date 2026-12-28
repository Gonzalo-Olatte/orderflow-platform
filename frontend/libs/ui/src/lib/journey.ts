import { Component, input } from '@angular/core';
import { Units } from './units';

const STATIONS = ['Por pagar', 'Pagada', 'En camino', 'Entregada'];

/** El recorrido de una orden: sus unidades se paran en la estación en la que van. */
@Component({
  selector: 'of-journey',
  imports: [Units],
  host: { role: 'list', '[class.small]': 'small()' },
  template: `
    @for (station of stations; track station) {
      <div
        role="listitem"
        [class.past]="$index < step()"
        [attr.aria-current]="$index === step() ? 'step' : null"
      >
        <span class="load">
          @if ($index === step()) {
            <of-units
              [gone]="step() > 1 ? units() : 0"
              [held]="step() < 2 ? units() : 0"
              [limit]="small() ? 12 : 24"
            />
          }
        </span>
        <span class="rail"></span>
        @if (!small()) {
          <span class="name">{{ station }}</span>
        }
      </div>
    }
  `,
  styles: `
    :host {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
    }

    .load {
      --unit: 20px;

      display: flex;
      align-items: flex-end;
      min-height: 48px;
      padding-bottom: 6px;
    }

    [aria-current] of-units {
      animation: arrive 0.5s ease both;
    }

    @keyframes arrive {
      from {
        opacity: 0;
        translate: -60px 0;
      }
    }

    .rail {
      position: relative;
      display: block;
      height: 4px;
      background: var(--track);
    }

    .past .rail {
      background: currentColor;
    }

    .rail::before {
      position: absolute;
      top: -4px;
      left: 0;
      width: 4px;
      height: 12px;
      background: var(--track);
      content: '';
    }

    .past .rail::before,
    [aria-current] .rail::before {
      background: currentColor;
    }

    .name {
      display: block;
      padding-top: 10px;
      color: var(--muted);
      font-size: 13px;
    }

    [aria-current] .name {
      color: var(--text);
      font-weight: 700;
    }

    :host(.small) .load {
      --unit: 9px;
      --unit-gap: 2px;

      min-height: 16px;
      padding-bottom: 4px;
    }

    :host(.small) .rail {
      height: 3px;
    }
  `,
})
export class Journey {
  readonly step = input.required<number>();
  readonly units = input.required<number>();
  readonly small = input(false);
  protected readonly stations = STATIONS;
}
