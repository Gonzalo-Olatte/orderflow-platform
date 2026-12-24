// Regla de ESLint con los límites de los micro frontends (docs/ui-spec.md §1.1): cada proyecto solo
// importa sus propios archivos, @orderflow/* por su nombre y paquetes de npm. Revisa todas las formas
// de importar: import, export … from, import(), tipos import('…') e
// import … = require().
import { dirname, join, relative } from 'node:path';

const FEDERATION =
  /^(@angular-architects\/native-federation|@softarc\/native-federation[\w-]*)(\/|$)/;
const PROJECT = /^(apps|libs)\/[^/]+\//;

function problem(source, file) {
  const project = PROJECT.exec(file)?.[0];
  if (project === undefined) return null;
  if (source.startsWith('.')) {
    const target = join(dirname(file), source).replaceAll('\\', '/');
    return `${target}/`.startsWith(project) ? null : 'outside';
  }
  if (/^\/|^(apps|libs|mf-[\w-]+|shell)(\/|$)/.test(source)) return 'outside';
  if (/^@orderflow\/[^/]+\//.test(source)) return 'deep';
  const mayFederate = project === 'apps/shell/' || /^apps\/[^/]+\/src\/main\.ts$/.test(file);
  return FEDERATION.test(source) && !mayFederate ? 'federation' : null;
}

export default {
  meta: {
    type: 'problem',
    schema: [],
    messages: {
      outside:
        'Sale del proyecto: lo compartido va en libs/ y se importa como @orderflow/<librería>.',
      deep: 'Importa la librería por su nombre, @orderflow/<librería>, y no un archivo interno.',
      federation: 'Solo el shell carga remotos. Para ir a otra vista, navega a su ruta.',
      computed: 'La dirección de un import() debe ser un texto fijo.',
    },
  },
  create(context) {
    const file = relative(import.meta.dirname, context.filename).replaceAll('\\', '/');
    const check = (node) => {
      if (!node) return;
      const fixed = node.type === 'TemplateLiteral' ? node.quasis[0].value.cooked : node.value;
      const isFixed =
        typeof fixed === 'string' && (node.type === 'Literal' || node.expressions?.length === 0);
      const messageId = isFixed ? problem(fixed, file) : 'computed';
      if (messageId) context.report({ node, messageId });
    };
    return {
      ImportDeclaration: (node) => check(node.source),
      ExportNamedDeclaration: (node) => check(node.source),
      ExportAllDeclaration: (node) => check(node.source),
      ImportExpression: (node) => check(node.source),
      TSImportType: (node) => check(node.source),
      TSExternalModuleReference: (node) => check(node.expression),
    };
  },
};
