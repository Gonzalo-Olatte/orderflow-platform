import { Component, input } from '@angular/core';
import { Icon, IconName } from './icon';

export type Tone = 'ok' | 'warn' | 'bad' | 'info' | 'neutral';

/** Estado con color, texto e ícono a la vez: nunca se lee solo por el color. */
@Component({
  selector: 'of-badge',
  imports: [Icon],
  host: { '[class]': 'tone()' },
  template: `
    @if (icon(); as icon) {
      <of-icon [name]="icon" [size]="13" />
    }
    <ng-content />
  `,
  styles: `
    :host {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      width: fit-content;
      padding: 5px 11px;
      border-radius: 10px;
      background: var(--tone-bg);
      color: var(--tone);
      font-size: 12px;
      font-weight: 700;
      white-space: nowrap;
    }
  `,
})
export class Badge {
  readonly tone = input<Tone>('neutral');
  readonly icon = input<IconName>();
}
