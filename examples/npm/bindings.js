'use strict';
// Read declaration files with the TypeScript checker. Never import target JS.
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');

// A compatible signature alone does not establish an API's runtime behavior.
// Only these methods may cross the Lodash boundary.
const approved = [
  'difference', 'drop', 'dropRight', 'first', 'head', 'initial', 'intersection',
  'last', 'nth', 'reverse', 'slice', 'sortedUniq', 'tail', 'take', 'takeRight',
  'union', 'uniq', 'xor'
];

function extract(file, lodash = false) {
  file = path.resolve(file);
  if (!/\.d\.[cm]?ts$/.test(file)) throw Error('Expected a .d.ts, .d.mts or .d.cts file');
  const program = ts.createProgram([file], {
    strict: true, types: [], lib: ['lib.es2020.d.ts'], noEmit: true,
    target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.NodeNext
  });
  const errors = ts.getPreEmitDiagnostics(program);
  if (errors.length) throw Error(ts.formatDiagnostics(errors.slice(0, 5), ts.createCompilerHost({})));
  const source = program.getSourceFile(file);
  const checker = program.getTypeChecker();
  const mod = checker.getSymbolAtLocation(source);
  const unalias = s => s.flags & ts.SymbolFlags.Alias ? checker.getAliasedSymbol(s) : s;
  const type = s => checker.getTypeOfSymbolAtLocation(unalias(s), source);
  // export = _ has members merged across the referenced interface declarations.
  const assignment = mod?.exports?.get('export=');
  const symbols = assignment ? type(assignment).getProperties()
    : mod ? checker.getExportsOfModule(mod)
    : source.statements.filter(ts.isFunctionDeclaration).map(n => checker.getSymbolAtLocation(n.name));
  const methods = Object.create(null), skipped = Object.create(null);
  const nonNull = t => checker.getNonNullableType(t);
  function arrayOf(t, item, input) {
    if (input) t = nonNull(t);
    const isList = input && t.symbol?.name === 'ArrayLike' &&
      t.symbol.declarations?.some(n => program.isSourceFileDefaultLibrary(n.getSourceFile()));
    return (checker.isArrayType(t) || isList) && t.typeArguments?.[0] === item;
  }

  function convert(sig) {
    if (sig.typeParameters?.length !== 1 || sig.thisParameter || !sig.parameters.length) return;
    const [item] = sig.typeParameters;
    const result = sig.getReturnType();
    const constraint = item.getConstraint();
    if (constraint) {
      // Lodash models mutating methods using a conditional writable-list
      // constraint. A fresh mutable array is supplied at the JS boundary.
      if (lodash && constraint.symbol?.name === 'MutableList' && result === item &&
          sig.parameters.length === 1 && type(sig.parameters[0]).aliasSymbol?.name === 'RejectReadonly' &&
          type(sig.parameters[0]).aliasTypeArguments?.[0] === item) {
        return {params: ['array'], result: 'array'};
      }
      return;
    }
    const optional = result.isUnion() && result.types.length === 2 &&
      result.types.includes(item) && result.types.some(t => t.flags & ts.TypeFlags.Undefined);
    if (!optional && !arrayOf(result, item, false)) return;
    const params = [];
    for (const param of sig.parameters) {
      const decl = param.valueDeclaration, t = type(param);
      if (decl.dotDotDotToken) {
        // Keep the existing two-list subset of variadic set operations.
        if (!checker.isArrayType(t) || !arrayOf(t.typeArguments[0], item, true) ||
            params.length > 1 || params.some(k => k !== 'array')) return;
        while (params.length < 2) params.push('array');
      } else if (arrayOf(t, item, true) && !decl.questionToken) {
        params.push('array');
      } else if (params.length && decl.questionToken && nonNull(t).flags === ts.TypeFlags.Number) {
        params.push('index?');
      } else return;
    }
    if (params[0] !== 'array') return;
    return {params, result: optional ? 'option' : 'array'};
  }

  for (const symbol of new Set(symbols)) {
    const name = symbol.name;
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(name)) continue;
    const sigs = type(symbol).getCallSignatures();
    if (!sigs.length) continue;
    const variants = new Set(sigs.map(convert).filter(Boolean).map(x => JSON.stringify(x)));
    if (variants.size === 1) methods[name] = JSON.parse([...variants][0]);
    else skipped[name] = variants.size ? 'ambiguous overloads' : 'unsupported signature';
  }
  return {methods, skipped};
}

function generate() {
  const {methods} = extract(require.resolve('@types/lodash/index.d.ts'), true);
  const selected = {};
  for (const name of approved) {
    if (!methods[name]) throw Error('Missing or incompatible declaration for lodash.' + name);
    selected[name] = methods[name];
  }
  const version = require('@types/lodash/package.json').version;
  return {format: 'unifer.npm/1', package: 'lodash', declarations: '@types/lodash@' + version,
          compiler: ts.version, methods: selected};
}

function declarations(methods) {
  const lines = [];
  for (const [name, {params, result}] of Object.entries(methods)) {
    const required = params.filter(k => !k.endsWith('?')).length;
    for (let n = required; n <= params.length; n++) {
      const args = params.slice(0, n).map((k, i) => (k === 'array' ? 'Array<T>' : 'int') + ' a' + i);
      const effects = params.slice(0, n).includes('index?') ? 'Npm, Overflow' : 'Npm';
      lines.push((result === 'option' ? 'Option<T>' : 'Array<T>') +
        ' ' + name + '<T>(' + args.join(', ') + ') where {' + effects + '};');
    }
  }
  return lines;
}

if (require.main === module) {
  try {
    const [mode, file, ...extra] = process.argv.slice(2);
    if (extra.length) throw Error('Too many arguments');
    if (mode === '--inspect' && file) {
      const {methods, skipped} = extract(file);
      console.log(JSON.stringify({declarations: declarations(methods), skipped}, null, 2));
    } else if (mode === '--check' && file) {
      const actual = JSON.parse(fs.readFileSync(file, 'utf8'));
      require('node:assert/strict').deepEqual(actual, generate());
      console.log('Lodash declarations match the bundled bindings.');
    } else if (!mode) console.log(JSON.stringify(generate(), null, 2));
    else throw Error('Usage: node bindings.js [--inspect FILE.d.ts | --check BINDINGS.json]');
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
module.exports = {extract, generate, declarations};
