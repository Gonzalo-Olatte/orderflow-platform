// Lo que scripts/generate-api.mjs decide sobre el OpenAPI y los archivos, sin tocar el disco.

const METHODS = ['get', 'post', 'put', 'patch', 'delete'];

/**
 * El mismo OpenAPI con un solo tag, para que salga una clase por API, y con el nombre de cada
 * función de Python como operación. FastAPI le agrega la ruta y el método
 * (`checkout_carts__cart_id__checkout_post`): sin quitarlos, el método sería ilegible.
 */
export function prepareSpec(spec, tag) {
  const seen = new Map();
  const paths = {};
  for (const [path, item] of Object.entries(spec.paths)) {
    paths[path] = { ...item };
    for (const method of METHODS.filter((name) => item[name])) {
      const id = item[method].operationId;
      const suffix = `${path.replace(/\W/g, '_')}_${method}`;
      const name = id.endsWith(suffix) ? id.slice(0, -suffix.length) : id;
      const route = `${method.toUpperCase()} ${path}`;
      if (seen.has(name)) {
        throw new Error(`"${name}" es el nombre de dos rutas: ${seen.get(name)} y ${route}`);
      }
      seen.set(name, route);
      paths[path][method] = { ...item[method], operationId: name, tags: [tag] };
    }
  }
  return { ...spec, paths };
}

/** Diferencias entre dos conjuntos de archivos (`Map` de ruta a contenido), una por archivo. */
export function compareTrees(committed, fresh) {
  const names = [...new Set([...committed.keys(), ...fresh.keys()])].sort();
  return names.flatMap((name) => {
    if (!committed.has(name)) return [`falta ${name}`];
    if (!fresh.has(name)) return [`sobra ${name}`];
    return committed.get(name) === fresh.get(name) ? [] : [`cambió ${name}`];
  });
}
