import eslint from '@eslint/js';
import angular from 'angular-eslint';
import { defineConfig } from 'eslint/config';
import tseslint from 'typescript-eslint';

// Límites de los micro frontends (docs/ui-spec.md §1.1): una aplicación solo importa sus propios
// archivos y @orderflow/*; una librería nunca importa una aplicación.
const boundary = (message, ...group) => ({ group, message });
const APPS = boundary(
  'Los remotos y el shell no se importan entre sí: lo compartido va en libs/.',
  '**/apps/**',
  '**/mf-*/**',
  '**/mf-*',
  '**/shell/**',
);
const LIB_SOURCES = boundary(
  'Importa la librería por su nombre: @orderflow/<librería>.',
  '**/libs/**',
  '@orderflow/*/*',
);

export default defineConfig(
  { ignores: ['dist/', 'coverage/', '.angular/', 'test-results/', 'playwright-report/'] },
  {
    files: ['**/*.ts'],
    extends: [
      eslint.configs.recommended,
      tseslint.configs.strictTypeChecked,
      tseslint.configs.stylisticTypeChecked,
      angular.configs.tsRecommended,
    ],
    processor: angular.processInlineTemplates,
    languageOptions: {
      parserOptions: {
        project: ['apps/*/tsconfig.spec.json', 'libs/*/tsconfig.spec.json', 'tsconfig.e2e.json'],
        tsconfigRootDir: import.meta.dirname,
      },
    },
    rules: {
      '@typescript-eslint/no-extraneous-class': ['error', { allowWithDecorator: true }],
      '@typescript-eslint/no-unused-vars': ['error', { argsIgnorePattern: '^_' }],
      '@angular-eslint/component-selector': [
        'error',
        { type: 'element', prefix: 'of', style: 'kebab-case' },
      ],
      'no-restricted-imports': ['error', { patterns: [APPS, LIB_SOURCES] }],
      'no-restricted-syntax': [
        'error',
        {
          selector:
            'ImportExpression > Literal[value=/(^|\\u002F)(apps|libs|shell|mf-[a-z]+)\\u002F/]',
          message: 'Un import() tampoco puede salir de la aplicación: usa rutas o @orderflow/*.',
        },
      ],
    },
  },
  {
    files: ['**/*.html'],
    extends: [angular.configs.templateRecommended, angular.configs.templateAccessibility],
  },
  {
    files: ['**/*.{js,mjs}'],
    extends: [eslint.configs.recommended],
    languageOptions: {
      globals: { console: 'readonly', process: 'readonly', URL: 'readonly' },
    },
  },
);
