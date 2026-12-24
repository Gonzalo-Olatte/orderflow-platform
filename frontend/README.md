# frontend

Panel de OrderFlow en Angular + TypeScript, construido como micro frontends con
[Native Federation](https://native-federation.com): un shell y un remoto por vista. Cada uno se
construye y se publica por separado, y si uno falla los demás siguen funcionando. Qué muestra cada
pantalla y por qué se eligió esta arquitectura está en [`docs/ui-spec.md`](../docs/ui-spec.md).

| Proyecto            | Qué es                                                                     | Puerto |
| ------------------- | -------------------------------------------------------------------------- | ------ |
| `apps/shell`        | Navegación, avisos, carga de los remotos y página de error                 | 4200   |
| `apps/mf-catalogo`  | Catálogo y stock                                                           | 4201   |
| `apps/mf-carrito`   | Carrito                                                                    | 4202   |
| `apps/mf-ordenes`   | Órdenes                                                                    | 4203   |
| `apps/mf-auditoria` | Línea de tiempo de auditoría                                               | 4204   |
| `libs/ui`           | Componentes compartidos (`@orderflow/ui`)                                  |        |
| `libs/api`          | Peticiones a las dos APIs y sus errores como `ApiError` (`@orderflow/api`) |        |
| `libs/live`         | Conexión en vivo (`@orderflow/live`)                                       |        |

Las cuatro vistas todavía muestran un mensaje de "en construcción": esta es la base sobre la que se
construyen.

## Instalar Node

El panel necesita Node 26 (también funciona con 24.15 o posterior). La versión que usa el CI está en
[`.nvmrc`](.nvmrc).

| Sistema       | Comando                                                                    |
| ------------- | -------------------------------------------------------------------------- |
| Windows       | `winget install OpenJS.NodeJS.LTS`                                         |
| Linux y macOS | `nvm install` dentro de `frontend/` ([nvm](https://github.com/nvm-sh/nvm)) |

Después, en una terminal nueva: `node --version`.

## Comandos

Desde `frontend/`. Entre paréntesis, el equivalente con `make` desde la raíz.

| Comando                | Qué hace                                                                          |
| ---------------------- | --------------------------------------------------------------------------------- |
| `npm ci`               | Instala las dependencias del lockfile (`make panel-install`).                     |
| `npm run dev`          | Shell y remotos con recarga automática en <http://localhost:4200> (`make panel`). |
| `npm run lint`         | ESLint, límites entre micro frontends y tipos (`make panel-lint` suma Prettier).  |
| `npm run format`       | Aplica Prettier.                                                                  |
| `npm test`             | `ng test` de cada proyecto con cobertura 100 % (`make panel-test`).               |
| `npm test -- shell ui` | Solo esos proyectos. También sirve con `build` y `dev`.                           |
| `npm run build`        | Build de producción del shell y de cada remoto, en `dist/`.                       |
| `npm run preview`      | Sirve esos builds, y otro panel con el carrito caído en <http://localhost:4210>.  |
| `npm run e2e`          | Playwright sobre los builds (`make panel-e2e` construye antes).                   |

La primera vez, Playwright necesita su navegador: `npx playwright install chromium`. Para usar uno ya
instalado: `PLAYWRIGHT_CHANNEL=msedge npm run e2e` (o `chrome`).

## Configuración por entorno

Dos archivos se sirven junto al shell y se pueden reemplazar sin recompilar nada:

- [`federation.manifest.json`](apps/shell/public/federation.manifest.json): dirección de cada remoto.
- [`config.json`](apps/shell/public/config.json): direcciones de orders-inventory y audit-catalog.

## Reglas

- Un remoto importa sus propios archivos y `@orderflow/*`, nunca otro remoto ni el shell. Lo comprueba
  una regla propia de ESLint, [`eslint-boundaries.js`](eslint-boundaries.js), que tiene sus pruebas.
- Para ir de una vista a otra se navega a su ruta.
- Las dependencias van con versión exacta. Angular y Native Federation se actualizan juntos.
