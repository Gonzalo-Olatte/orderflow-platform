import { join } from 'node:path';
import { describe, it } from 'node:test';
import { RuleTester } from 'eslint';
import tseslint from 'typescript-eslint';
import rule from './eslint-boundaries.js';

RuleTester.describe = describe;
RuleTester.it = it;

const inFile = (file) => (code) => ({ code, filename: join(import.meta.dirname, file) });
const cart = inFile('apps/mf-carrito/src/app/cart-page.ts');
const cartMain = inFile('apps/mf-carrito/src/main.ts');
const shell = inFile('apps/shell/src/app/remote-loader.ts');
const api = inFile('libs/api/src/lib/api-client.ts');
const rejected = (messageId, ...cases) =>
  cases.map((testCase) => ({ ...testCase, errors: [{ messageId }] }));

new RuleTester({ languageOptions: { parser: tseslint.parser } }).run('boundaries', rule, {
  valid: [
    cart("import { routes } from './routes';"),
    cart("import { StateMessage } from '@orderflow/ui';"),
    cart("import { Component } from '@angular/core';"),
    cart("export const page = () => import('./cart-page');"),
    cart('export const total = 1;'),
    cartMain("import { initFederation } from '@angular-architects/native-federation';"),
    shell("import type { NativeFederationResult } from '@angular-architects/native-federation';"),
    api("import { Toasts } from '@orderflow/ui';"),
    inFile('e2e/panel.spec.ts')("import config from '../playwright.config';"),
  ],
  invalid: [
    ...rejected(
      'outside',
      cart("import { OrdersPage } from '../../../mf-ordenes/src/app/orders-page';"),
      cart("import { Shell } from 'apps/shell/src/app/shell';"),
      cart("import { Toasts } from '../../../../libs/ui/src';"),
      cart("export const page = () => import('../../../mf-ordenes/src/app/orders-page');"),
      cart('export const page = () => import(`../../../mf-ordenes/src/app/orders-page`);'),
      cart("export type Page = import('../../../mf-ordenes/src/app/orders-page').OrdersPage;"),
      cart("export * from '../../../mf-ordenes/src/app/routes';"),
      cart("import routes = require('../../../mf-ordenes/src/app/routes');"),
      api("export { Toasts } from '../../../ui/src/lib/toasts';"),
      api("import { Shell } from '../../../../apps/shell/src/app/shell';"),
    ),
    ...rejected('deep', cart("import { Toasts } from '@orderflow/ui/src/lib/toasts';")),
    ...rejected(
      'federation',
      cart("import { loadRemoteModule } from '@angular-architects/native-federation';"),
      cart("import { initFederation } from '@softarc/native-federation-orchestrator';"),
      api("import { loadRemoteModule } from '@angular-architects/native-federation';"),
    ),
    ...rejected('computed', cart('export const load = (name: string) => import(name);')),
  ],
});
