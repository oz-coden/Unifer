'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const {extract, generate, declarations, profile: buildProfile} = require('./bindings');

const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'unifer-types-'));
try {
  const file = path.join(dir, 'index.d.ts');
  fs.writeFileSync(path.join(dir, 'index.js'), 'throw Error("target JavaScript ran")');
  fs.writeFileSync(file, `
    type Items<A> = ReadonlyArray<A>;
    export declare function uniq<T>(array: readonly T[]): T[];
    export declare function select<A>(xs: Items<A>, n?: number): A | undefined;
    export declare function combine<X>(xs: X[], ys: X[]): X[];
    export declare function bad<T>(xs: Array<T>): any;
    export declare function mismatched<T>(xs: T[]): number[];
    export declare function callback<T>(xs: T[], f: (x: T) => T): T[];
    export declare function optionalResult<T>(xs: T[]): T[] | undefined;
    export declare function conflict<T>(xs: T[]): T[];
    export declare function conflict<T>(xs: T[]): T | undefined;
    declare function hidden<T>(xs: T[]): T[];
    export {};
  `);
  const {methods, skipped} = extract(file);
  assert.deepEqual(Object.keys(methods).sort(), ['combine', 'select', 'uniq']);
  assert.equal(skipped.conflict, 'ambiguous overloads');
  assert.equal(Object.keys(skipped).length, 5);
  assert.ok(declarations(methods).includes('Array<T> uniq<T>(Array<T> a0) where {Npm};'));
  assert.ok(declarations(methods).includes('Option<T> select<T>(Array<T> a0, int a1) where {Npm, Overflow};'));
  fs.writeFileSync(file, 'export declare function oops<T>(xs: T[]): NotDeclared;');
  assert.throws(() => extract(file), /NotDeclared/);
  const interop = require('./interop/bindings.json');
  const bindings = buildProfile('unifer-labels', path.join(__dirname, 'interop/labels/index.d.ts'),
                                Object.keys(interop.methods), 'index.d.ts');
  assert.deepEqual(bindings, interop);
  assert.ok(declarations(bindings.methods).some(s => s.startsWith('await (String text, bool active) transform')));
  fs.writeFileSync(file, `
    export declare function opt(x: {label: string, flag?: boolean}): boolean;
    export declare function nested(x: {label: string, flags: {a: boolean}}): boolean;
    export declare function fn(x: (s: string) => Promise<string>): string;
    export declare function unsupported(x: string): Promise<number>;
    export declare function valid(x: string): Promise<string[]>;
    export declare function cb(x: (b: boolean) => string): boolean;
  `);
  const more = extract(file);
  assert.deepEqual(Object.keys(more.methods).sort(), ['cb', 'valid']);
  assert.equal(more.methods.valid.promise, true);
  assert.deepEqual(more.methods.cb.params, [{callback:['bool','String']}]);
  const profile = generate();
  assert.equal(profile.methods.last.result, 'option');
  assert.deepEqual(profile.methods.slice.params, ['array', 'index?', 'index?']);
  assert.equal(profile.methods.compact, undefined);
  const validator = generate('validator');
  assert.deepEqual(validator.methods.isEmail, {params:['String'], result:'bool'});
  assert.deepEqual(validator.methods.equals, {params:['String','String'], result:'bool'});
  const custom = buildProfile('change-case', path.join(__dirname, 'node_modules/change-case/dist/index.d.ts'),
                              ['kebabCase', 'split'], 'index.d.ts');
  assert.equal(custom.style, 'namespace');
  assert.deepEqual(custom.methods.split, {params:['String'],result:'Array<String>'});
  assert.equal(custom.methods.camelCase, undefined);
  const fixture = require('./change-case.json');
  assert.deepEqual(buildProfile('change-case', path.join(__dirname, 'node_modules/change-case/dist/index.d.ts'),
                                Object.keys(fixture.methods), 'index.d.ts'), fixture);
  assert.throws(() => buildProfile('node:fs', file, ['uniq']), /package name/);
  console.log('Bundled and custom npm declarations checked');
} finally {
  fs.rmSync(dir, {recursive:true, force:true});
}
