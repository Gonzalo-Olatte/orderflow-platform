// Lo que comparten el shell y los remotos. Cada build publica en su remoteEntry.json la versión de
// Angular, de RxJS y de @orderflow/*, que es la del workspace.
import { readFileSync } from 'node:fs';
import {
  fromPackageJson,
  mappingsFromWorkspace,
} from '@angular-architects/native-federation/config';

const { version } = JSON.parse(readFileSync(new URL('./package.json', import.meta.url), 'utf8'));

// Una sola copia de cada librería aunque un remoto se despliegue con otra versión: con dos copias
// de Angular el remoto falla al mostrarse, y con dos de @orderflow/* se pierde el estado común.
// Las versiones incompatibles las detiene el paso de despliegue (docs/ui-spec.md §1.1).
const singleCopy = {
  singleton: true,
  strictVersion: false,
  requiredVersion: { range: '^' },
};

export const shared = fromPackageJson(singleCopy)
  // Las fuentes son solo CSS: cada build las incluye en sus estilos.
  .skip(['es-module-shims', '@fontsource/barlow', '@fontsource/barlow-condensed'])
  .patch(['@angular/*'], { includeSecondaries: { keepAll: true } });

export const sharedMappings = mappingsFromWorkspace({ ...singleCopy, version }).only([
  '@orderflow/*',
]);

export const skip = ['rxjs/ajax', 'rxjs/fetch', 'rxjs/testing', 'rxjs/webSocket'];

export const features = { denseChunking: true, denseExternals: true };
