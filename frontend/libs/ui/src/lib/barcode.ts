import { Component, computed, input } from '@angular/core';

// Code 39: nueve trazos por carácter (barra, espacio, barra…); 1 es un trazo ancho.
const CODE: Readonly<Record<string, string>> = {
  '0': '000110100',
  '1': '100100001',
  '2': '001100001',
  '3': '101100000',
  '4': '000110001',
  '5': '100110000',
  '6': '001110000',
  '7': '000100101',
  '8': '100100100',
  '9': '001100100',
  A: '100001001',
  B: '001001001',
  C: '101001000',
  D: '000011001',
  E: '100011000',
  F: '001011000',
  G: '000001101',
  H: '100001100',
  I: '001001100',
  J: '000011100',
  K: '100000011',
  L: '001000011',
  M: '101000010',
  N: '000010011',
  O: '100010010',
  P: '001010010',
  Q: '000000111',
  R: '100000110',
  S: '001000110',
  T: '000010110',
  U: '110000001',
  V: '011000001',
  W: '111000000',
  X: '010010001',
  Y: '110010000',
  Z: '011010000',
  '-': '010000101',
  '*': '010010100',
};

/** Código de barras Code 39 con su texto debajo, como en una etiqueta. */
@Component({
  selector: 'of-barcode',
  template: `@if (drawing(); as drawing) {
      <svg
        aria-hidden="true"
        [attr.viewBox]="'0 0 ' + drawing.width + ' 40'"
        preserveAspectRatio="none"
      >
        <path [attr.d]="drawing.path" />
      </svg>
    }
    {{ value() }}`,
  styles: `
    :host {
      display: block;
      padding: 6px 10px 4px;
      border-radius: 4px;
      background: #ffffff;
      color: #000000;
      font-family: var(--mono);
      font-size: 12px;
      letter-spacing: 0.18em;
      text-align: center;
    }

    svg {
      display: block;
      width: 100%;
      height: var(--barcode, 40px);
      margin-bottom: 4px;
    }

    path {
      fill: #000000;
    }
  `,
})
export class Barcode {
  readonly value = input.required<string>();
  /** `null` si algún carácter no existe en Code 39: mejor solo el texto que un código equivocado. */
  protected readonly drawing = computed(() => {
    let x = 0;
    let path = '';
    for (const char of `*${this.value().toUpperCase()}*`) {
      const strokes = CODE[char];
      if (strokes === undefined) return null;
      for (const [index, wide] of strokes.split('').entries()) {
        const width = wide === '1' ? 3 : 1;
        if (index % 2 === 0) path += `M${String(x)} 0h${String(width)}v40h-${String(width)}z`;
        x += width;
      }
      x += 1;
    }
    return { path, width: x - 1 };
  });
}
