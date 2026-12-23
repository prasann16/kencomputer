import { createParser } from '../vendor/openui.js';

// Only component references and rows of literal strings. No runtime, tool provider,
// state expressions, URL actions or model-provided HTML.
export function cardParser(catalog) {
  const ref = name => ({ $ref: '#/$defs/' + name });
  const str = { type: 'string' };
  const array = items => ({ type: 'array', items });
  const define = (id, properties) => ({ id, type: 'object', properties,
    required: Object.keys(properties), additionalProperties: false });
  const names = Object.keys(catalog);
  const $defs = { Card: define('Card', { title: str, items: array({ anyOf: names.map(ref) }) }) };
  for (const name of names) $defs[name] = define(name, { rows: array(array(str)) });
  const properties = Object.fromEntries(Object.keys($defs).map(name => [name, ref(name)]));
  const parser = createParser({ type: 'object', properties, $defs }, 'Card');

  return source => {
    if (typeof source !== 'string' || source.length > 24000) return null;
    const { root, meta, stateDeclarations, queryStatements, mutationStatements } = parser.parse(source);
    if (!root || root.typeName !== 'Card' || root.partial || root.hasDynamicProps ||
        meta.incomplete || meta.errors.length || meta.orphaned.length || meta.unresolved.length ||
        queryStatements.length || mutationStatements.length || Object.keys(stateDeclarations).length) return null;
    const { title, items } = root.props;
    if (!title || !items.length || items.length > 6 || items.length + 1 !== meta.statementCount) return null;
    for (const { typeName, props, partial, hasDynamicProps } of items) {
      const rows = props.rows;
      if (partial || hasDynamicProps || !names.includes(typeName) || !rows?.length || rows.length > 40) return null;
      const fields = catalog[typeName].split(',');
      const table = ['Table', 'Compare'].includes(typeName);
      const min = table ? rows[0].length : fields.filter(f => !f.endsWith('?')).length;
      const max = table ? min : fields.length;
      if (table && (rows.length < 2 || min < 2 || min > 8)) return null;
      if (!rows.every(row => Array.isArray(row) && row.length >= min && row.length <= max &&
          row.every(cell => typeof cell === 'string' && cell.trim()))) return null;
    }
    return { title, items };
  };
}
