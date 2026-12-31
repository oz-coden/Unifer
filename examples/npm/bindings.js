'use strict';
// Read declaration files with the TypeScript checker. Never import target JS.
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');

// A compatible signature alone does not establish an API's runtime behavior.
// Keep method selection separate from the extracted signatures.
const bundled = {lodash: [
  'difference', 'drop', 'dropRight', 'first', 'head', 'initial', 'intersection',
  'last', 'nth', 'reverse', 'slice', 'sortedUniq', 'tail', 'take', 'takeRight',
  'union', 'uniq', 'xor'
], validator: [
  'equals', 'escape', 'isAscii', 'isEmail', 'isEmpty', 'isHexColor', 'isInt',
  'isJSON', 'isLowercase', 'isUUID', 'isUppercase', 'ltrim', 'rtrim', 'trim', 'unescape'
]};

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

  function primitive(t) {
    if (t.flags === ts.TypeFlags.String) return 'String';
    if (t.flags & ts.TypeFlags.Boolean) return 'bool';
    if (checker.isArrayType(t) && t.typeArguments[0].flags === ts.TypeFlags.String)
      return 'Array<String>';
  }

  function concrete(t, parameter = false) {
    const simple = primitive(t);
    if (simple) return simple;
    if (!(t.flags & ts.TypeFlags.Object) || checker.isArrayType(t) ||
        t.getConstructSignatures().length || checker.getIndexInfosOfType(t).length) return;
    const calls = t.getCallSignatures();
    if (calls.length) {
      if (!parameter || calls.length !== 1 || t.getProperties().length) return;
      const fn = calls[0], p = fn.parameters[0];
      if (fn.typeParameters || fn.thisParameter || fn.parameters.length !== 1 ||
          p.valueDeclaration?.questionToken || p.valueDeclaration?.dotDotDotToken) return;
      const callback = [primitive(type(p)), primitive(fn.getReturnType())];
      if (callback.every(v => v === 'String' || v === 'bool')) return {callback};
      return;
    }
    const props = t.getProperties();
    if (props.length < 2 || props.length > 8) return;
    const fields = [];
    for (const p of props) {
      const kind = primitive(type(p));
      if (!kind || (p.flags & ts.SymbolFlags.Optional) || !p.valueDeclaration ||
          !ts.isPropertySignature(p.valueDeclaration) || !/^[A-Za-z][A-Za-z0-9_]*$/.test(p.name) ||
          ['prototype','constructor','then'].includes(p.name)) return;
      fields.push([p.name, kind]);
    }
    return {fields};
  }

  function convert(sig) {
    // Project only the required prefix. In particular, optional options
    // objects use the library defaults and do not cross the boundary.
    if (!sig.typeParameters && !sig.thisParameter) {
      const params = [];
      for (const p of sig.parameters) {
        if (p.valueDeclaration.questionToken || p.valueDeclaration.dotDotDotToken) break;
        const kind = concrete(type(p), true);
        if (!kind) return;
        params.push(kind);
      }
      const out = sig.getReturnType();
      const promise = out.symbol?.name === 'Promise' &&
        out.symbol.declarations?.some(n => program.isSourceFileDefaultLibrary(n.getSourceFile()));
      const result = concrete(promise ? checker.getPromisedTypeOfPromise(out) : out);
      if (result && params.length && params.length <= 8)
        return promise ? {params, result, promise:true} : {params, result};
      return;
    }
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
  return {methods, skipped, style: assignment ? "default" : "namespace", module: !!mod};
}

function profile(name, file, names, declarations, builtin = false) {
  if (!/^(?:@[a-z0-9][a-z0-9._-]*\/)?[a-z0-9][a-z0-9._-]*$/.test(name) ||
      require('node:module').isBuiltin(name) || !names.length)
    throw Error('Expected an npm package name and an explicit list of exports');
  const {methods, style, module} = extract(file, builtin && name === 'lodash');
  if (!module) throw Error('Expected a module declaration file');
  const selected = Object.create(null);
  for (const key of names) {
    if (!/^[A-Za-z][A-Za-z0-9_]*$/.test(key) || ['constructor','prototype','default'].includes(key) ||
        !methods[key] || selected[key]) throw Error('Missing, unsupported or repeated export: ' + key);
    selected[key] = methods[key];
  }
  return {format: 'unifer.npm/1', package: name, style, declarations, compiler: ts.version, methods: {...selected}};
}

function generate(name = 'lodash') {
  if (!Object.hasOwn(bundled, name)) throw Error('Unknown bundled package');
  const pkg = '@types/' + name;
  const file = require.resolve(pkg + '/index.d.ts');
  return profile(name, file, bundled[name], pkg + '@' + require(pkg + '/package.json').version, true);
}

function declarations(methods) {
  function show(t) {
    if (t.fields) return '(' + t.fields.map(([k,v]) => v + ' ' + k).join(', ') + ')';
    if (t.callback) return '(' + t.callback[0] + ') -> ' + t.callback[1];
    return t;
  }
  const lines = [];
  for (const [name, {params, result, promise}] of Object.entries(methods)) {
    const required = params.filter(k => k !== 'index?').length;
    for (let n = required; n <= params.length; n++) {
      const args = params.slice(0, n).map((k, i) => (k === 'array' ? 'Array<T>' : k === 'index?' ? 'int' : show(k)) + ' a' + i);
      const effects = params.slice(0, n).includes('index?') ? 'Npm, Overflow' : 'Npm';
      lines.push((promise ? 'await ' : '') + (result === 'option' ? 'Option<T>' : result === 'array' ? 'Array<T>' : show(result)) +
        ' ' + name + (params[0] === 'array' ? '<T>(' : '(') + args.join(', ') + ') where {' + effects + '};');
    }
  }
  return lines;
}

if (require.main === module) {
  try {
    const [mode, file, ...extra] = process.argv.slice(2);
    if (mode === '--package' && file && extra.length > 1) {
      const [types, ...names] = extra;
      console.log(JSON.stringify(profile(file, types, names, path.basename(types)), null, 2));
    } else if (extra.length) throw Error('Too many arguments');
    else if (mode === '--inspect' && file) {
      const {methods, skipped} = extract(file);
      console.log(JSON.stringify({declarations: declarations(methods), skipped}, null, 2));
    } else if (mode === '--check' && file) {
      const actual = JSON.parse(fs.readFileSync(file, 'utf8'));
      require('node:assert/strict').deepEqual(actual, generate(actual.package));
      console.log(actual.package + ' declarations match the bundled bindings.');
    } else if (!mode || (mode === '--bundled' && file)) console.log(JSON.stringify(generate(file), null, 2));
    else throw Error('Usage: node bindings.js [--inspect FILE.d.ts | --check BINDINGS.json | --bundled NAME | --package NAME FILE.d.ts EXPORT...]');
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
module.exports = {extract, profile, generate, declarations};
