"""ES2020 helpers and expressions for the Web IR. Type annotations are optional."""
import re

from typed_ops import CALLBACKS

CLASS_HELPERS = r'''
/*declare const classBrand: unique symbol;*/
/*type Instance<K extends string = string> = {readonly [classBrand]: K};*/
/*type Layout = {kind: string, slots: readonly unknown[]};*/
const instances = new WeakMap/*<object, Layout>*/();
function instance(kind/*: string*/, slots/*: unknown[]*/)/*: Instance*/ {
  const value = Object.freeze(Object.create(null));
  instances.set(value, {kind, slots: Object.freeze(slots)});
  return value;
}
function layout(value/*: Instance*/) {
  const stored = instances.get(value);
  if (!stored) throw new TypeError("InvalidArguments");
  return stored;
}
function requireKind(value/*: Instance*/, allowed/*: string[]*/) {
  if (!allowed.includes(layout(value).kind)) throw new TypeError("InvalidArguments");
}
function slot/*<T>*/(value/*: Instance*/, at/*: number*/)/*: T*/ {
  return layout(value).slots[at]/* as T*/;
}
function replaceFields(value/*: Instance*/, edits/*: [number, unknown][]*/) {
  const stored = layout(value);
  const next = stored.slots.slice();
  for (const [i, v] of edits) next[i] = v;
  return instance(stored.kind, next);
}
function dispatch/*<T>*/(value/*: Instance*/, methods/*: Record<string, () => T>*/)/*: T*/ {
  const method = methods[layout(value).kind];
  if (!method) throw new Error("MissingMethod");
  return method();
}
'''

# Only the delimited type fragments differ between the two module targets.
HELPERS = r'''
/*declare const iterableBrand: unique symbol;*/
/*type Stream<T> = {readonly [iterableBrand]: ["Stream", T]};*/
/*type Sequence<T> = {readonly [iterableBrand]: ["Sequence", T]};*/
/*type Lazy<T> = Stream<T> | Sequence<T>;*/
const pipelines = new WeakMap/*<object, {key: string, open: () => Iterable<unknown>}>*/();
function pipeline/*<T extends object>*/(shape/*: Shape*/, open/*: () => Iterable<unknown>*/)/*: T*/ {
  const value = Object.freeze(Object.create(null));
  pipelines.set(value, {key: JSON.stringify(shape), open});
  return value;
}
function iterate/*<T>*/(value/*: Lazy<T>*/)/*: Iterable<T>*/ {
  const stored = pipelines.get(value);
  if (!stored) throw new TypeError("InvalidArguments");
  return stored.open()/* as Iterable<T>*/;
}
function* rangeValues(r/*: IntRange*/) {
  for (let i = r.start; r.step > 0n ? i < r.stop : i > r.stop; i += r.step) yield i;
}
function limitValues/*<T, R extends object>*/(shape/*: Shape*/, src/*: Lazy<T>*/, n/*: bigint*/, take/*: boolean*/)/*: R*/ {
  if (n < 0n) throw new Error("DomainError");
  return pipeline(shape, function* () {
    if (take && n === 0n) return;
    let left = n;
    for (const x of iterate(src)) {
      if (take) {
        yield x;
        if (--left === 0n) return;
      } else if (left > 0n) left--;
      else yield x;
    }
  });
}
function lazyFirst/*<T>*/(src/*: Lazy<T>*/)/*: Option<T>*/ {
  for (const x of iterate(src)) return some(x);
  return none();
}
/*type Memo = (args: unknown[]) => unknown;*/
function memoSame(a/*: unknown*/, b/*: unknown*/)/*: boolean*/ {
  if (a === b) return true;
  if ((isScalar(a) || isScalar(b)) && (isScalar(a) || typeof a === "bigint")
      && (isScalar(b) || typeof b === "bigint")) return numberTest("===",a,b);
  if (a instanceof Map && b instanceof Map || a instanceof Set && b instanceof Set)
    return memoSame([...a], [...b]);
  if (Array.isArray(a) && Array.isArray(b))
    return tuples.get(a) === tuples.get(b) && a.length === b.length && a.every((x, i) => memoSame(x, b[i]));
  if (a && b && typeof a === "object" && typeof b === "object" && jsonParts.has(a) && jsonParts.has(b))
    return sameJson(a, b);
  /*MEMO_INSTANCES*/
  if (a && b && typeof a === "object" && typeof b === "object" && "tag" in a && "tag" in b)
    return a.tag === b.tag && (a.tag === "None" || ("value" in a && "value" in b && memoSame(a.value, b.value)));
  if (isRange(a) && isRange(b)) return a.start === b.start && a.stop === b.stop && a.step === b.step;
  return false;
}
function memoizeValue/*<A extends unknown[]>*/(f/*: (...a: A) => unknown*/, capacity/*: bigint*/)/*: Memo*/ {
  if (capacity <= 0n) throw new Error("DomainError");
  const cache/*: {args: unknown[], result: unknown}[]*/ = [];
  return (args/*: unknown[]*/) => {
    const index = cache.findIndex(e => memoSame(e.args, args));
    if (index >= 0) {
      const entry = cache.splice(index, 1)[0];
      cache.push(entry);
      return entry.result;
    }
    const result = f(...(args/* as A*/));
    cache.push({args, result});
    if (BigInt(cache.length) > capacity) cache.shift();
    return result;
  };
}
function memoCall/*<T>*/(f/*: Memo*/, args/*: unknown[]*/)/*: T*/ {
  return f(args)/* as T*/;
}
function quoteText(s/*: string*/) {
  const q = s.includes("'") && !s.includes('"') ? '"' : "'";
  let out = q;
  for (const c of s) {
    if (c === q || c === "\\") out += "\\" + c;
    else if (c === "\n") out += "\\n";
    else if (c === "\r") out += "\\r";
    else if (c === "\t") out += "\\t";
    else if (c !== " " && /[\p{C}\p{Z}]/u.test(c)) {
      const n = c.codePointAt(0) ?? 0;
      const width = n < 256 ? 2 : n < 65536 ? 4 : 8;
      out += (width === 2 ? "\\x" : width === 4 ? "\\u" : "\\U") + n.toString(16).padStart(width, "0");
    } else out += c;
  }
  return out + q;
}
/*type Failure = string;*/
const faultNames = new Set(["PreconditionViolation", "PostconditionViolation", "InvariantViolation",
    "ConstraintViolation", "DivisionByZero", "Overflow", "IndexOutOfBounds", "DomainError", "FormatError", "PermissionDenied", "NetworkError", "AssertionError"]);
function failure(e/*: unknown*/)/*: Failure*/ {
  if (e instanceof Error && faultNames.has(e.message)) return e.message;
  throw e;
}
/*type Result<T,E> = {readonly tag: "Ok", readonly value: T} | {readonly tag: "Err", readonly value: E};*/
function ok/*<T>*/(value/*: T*/)/*: Result<T,never>*/ { return Object.freeze({tag:"Ok", value}); }
function err/*<E>*/(value/*: E*/)/*: Result<never,E>*/ { return Object.freeze({tag:"Err", value}); }
function okValue/*<T,E>*/(v/*: Result<T,E>*/)/*: T*/ {
  if (v.tag !== "Ok") throw new Error("MissingValue");
  return v.value;
}
function errValue/*<T,E>*/(v/*: Result<T,E>*/)/*: E*/ {
  if (v.tag !== "Err") throw new Error("MissingValue");
  return v.value;
}
function mapResult/*<T,U,E>*/(v/*: Result<T,E>*/, f/*: (x:T) => U*/)/*: Result<U,E>*/ {
  return v.tag === "Ok" ? ok(f(v.value)) : v;
}
function bindResult/*<T,U,E>*/(v/*: Result<T,E>*/, f/*: (x:T) => Result<U,E>*/)/*: Result<U,E>*/ {
  return v.tag === "Ok" ? f(v.value) : v;
}
function mapError/*<T,E,F>*/(v/*: Result<T,E>*/, f/*: (x:E) => F*/)/*: Result<T,F>*/ {
  return v.tag === "Err" ? err(f(v.value)) : v;
}
/*declare const jsonBrand: unique symbol;*/
/*type Json = {readonly [jsonBrand]: true};*/
const jsonParts = new WeakMap/*<object, unknown>*/();
function jsonNode(value/*: unknown*/)/*: Json*/ {
  const node = Object.freeze(Object.create(null));
  jsonParts.set(node, value);
  return node;
}
// Keep decimal precision and scale without converting a JSON number to a double.
class JsonDecimal {
  /*readonly text: string;*/
  /*readonly key: string;*/
  constructor(token/*: string*/) {
    const sign = token.startsWith("-") ? "-" : "";
    const [raw, exp] = token.slice(sign.length).split(/[eE]/);
    const [whole, fraction = ""] = raw.split(".");
    const digits = (whole + fraction).replace(/^0+(?=\d)/, "");
    const scale = BigInt(exp || "0") - BigInt(fraction.length);
    const adjusted = scale + BigInt(digits.length - 1);
    if (adjusted > 999999999999999999n || scale < -1999999999999999997n) throw new Error();
    const significant = digits.replace(/0+$/, "");
    this.key = significant ? sign + significant + "e" + adjusted : "0";
    if (scale > 0n || adjusted < -6n) {
      this.text = sign + digits[0] + (digits.length > 1 ? "." + digits.slice(1) : "")
          + "E" + (adjusted >= 0n ? "+" : "") + adjusted;
    } else {
      const dot = Number(adjusted) + 1;
      this.text = sign + (scale === 0n ? digits : dot > 0 ? digits.slice(0,dot) + "." + digits.slice(dot)
          : "0." + "0".repeat(-dot) + digits);
    }
  }
}
function sameJson(a/*: object*/, b/*: object*/) {
  const x = jsonParts.get(a), y = jsonParts.get(b);
  if (x instanceof JsonDecimal || y instanceof JsonDecimal) {
    const key = (v/*: unknown*/) => typeof v === "bigint" ? new JsonDecimal(String(v)).key
        : v instanceof JsonDecimal ? v.key : undefined;
    return key(x) === key(y);
  }
  return same(x, y);
}
function validString(x/*: string*/) {
  if (/[\uD800-\uDFFF]/u.test(x)) throw new Error();
  return x;
}
function parseJson(text/*: string*/)/*: Result<Json,string>*/ {
  let pos = 0;
  const token = /"(?:[^"\\\x00-\x1f]|\\.)*"|-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null/y;
  function whitespace() {
    while (pos < text.length && " \r\n\t".includes(text[pos])) pos++;
  }
  function take(c/*: string*/) {
    whitespace();
    if (text[pos] !== c) return false;
    pos++;
    return true;
  }
  function value()/*: Json*/ {
    if (take("[")) {
      const xs/*: Json[]*/ = [];
      if (!take("]")) {
        do { xs.push(value()); } while (take(","));
        if (!take("]")) throw new Error();
      }
      return jsonNode(Object.freeze(xs));
    }
    if (take("{")) {
      const pairs = new Map/*<string, Json>*/();
      if (!take("}")) {
        do {
          whitespace();
          token.lastIndex = pos;
          const key = token.exec(text)?.[0];
          if (!key || key[0] !== '"') throw new Error();
          pos = token.lastIndex;
          const name = validString(JSON.parse(key));
          if (pairs.has(name) || !take(":")) throw new Error();
          pairs.set(name, value());
        } while (take(","));
        if (!take("}")) throw new Error();
      }
      return jsonNode(pairs);
    }
    token.lastIndex = pos;
    const part = token.exec(text)?.[0];
    if (!part) throw new Error();
    pos = token.lastIndex;
    if (part[0] === '"') return jsonNode(validString(JSON.parse(part)));
    if (part === "null" || part === "true" || part === "false") return jsonNode(JSON.parse(part));
    return jsonNode(/[.eE]/.test(part) ? new JsonDecimal(part) : BigInt(part));
  }
  try {
    const node = value();
    whitespace();
    if (pos !== text.length) throw new Error();
    return ok(node);
  } catch { return err("InvalidJson"); }
}
function jsonText(x/*: unknown*/)/*: string*/ {
  if (x === null || typeof x === "boolean" || typeof x === "bigint" || x instanceof JsonDecimal)
    return x instanceof JsonDecimal ? x.text : String(x);
  if (isScalar(x) && x.kind === "rat") {
    const text = numberText(x);
    if (text.includes("/")) throw new Error("NonTerminatingDecimal");
    return text;
  }
  if (typeof x === "string") return JSON.stringify(validString(x));
  if (Array.isArray(x)) return "[" + x.map(jsonText).join(",") + "]";
  if (x instanceof Map) return "{" + Array.from(x, ([k,v]) => {
    if (typeof k !== "string") throw new Error("ExpectedStringMap");
    return jsonText(k) + ":" + jsonText(v);
  }).join(",") + "}";
  if (x && typeof x === "object" && jsonParts.has(x)) return jsonText(jsonParts.get(x));
  throw new Error();
}
function toJson(x/*: unknown*/)/*: Result<string,string>*/ {
  try { return ok(jsonText(x)); }
  catch (e) {
    return err(e instanceof Error && ["ExpectedStringMap", "NonTerminatingDecimal"].includes(e.message)
      ? e.message : "InvalidJsonValue");
  }
}
function jsonGet(j/*: Json*/, key/*: string*/)/*: Option<Json>*/ {
  const x = jsonParts.get(j);
  return x instanceof Map && x.has(key) ? some(x.get(key)) : none();
}
function jsonAt(j/*: Json*/, i/*: bigint*/)/*: Option<Json>*/ {
  const x = jsonParts.get(j);
  if (!Array.isArray(x)) return none();
  if (i < 0n) i += BigInt(x.length);
  return i >= 0n && i < x.length ? some(x[Number(i)]) : none();
}
function jsonInt(j/*: Json*/) {
  const x = jsonParts.get(j);
  return typeof x === "bigint" ? some(x) : none();
}
function jsonString(j/*: Json*/) {
  const x = jsonParts.get(j);
  return typeof x === "string" ? some(x) : none();
}
function jsonBool(j/*: Json*/) {
  const x = jsonParts.get(j);
  return typeof x === "boolean" ? some(x) : none();
}
function jsonArray(j/*: Json*/)/*: Option<readonly Json[]>*/ {
  const x = jsonParts.get(j);
  return Array.isArray(x) ? some(x) : none();
}

/*type Option<T> = {readonly tag: "None"} | {readonly tag: "Some", readonly value: T};*/
/*type Shape = string | Shape[];*/
function some/*<T>*/(value/*: T*/)/*: Option<T>*/ {
  return Object.freeze({tag: "Some", value});
}
function none()/*: {readonly tag: "None"}*/ {
  return Object.freeze({tag: "None"});
}
function unwrap/*<T>*/(x/*: Option<T>*/)/*: T*/ {
  if (x.tag !== "Some") throw new Error("MissingValue");
  return x.value;
}
function fallback/*<T>*/(x/*: Option<T>*/, other/*: T*/)/*: T*/ {
  return x.tag === "Some" ? x.value : other;
}
function lookup/*<K, V>*/(m/*: ReadonlyMap<K, V>*/, key/*: K*/)/*: Option<V>*/ {
  const value = m.get(key);
  return value === undefined ? none() : some(value);
}
function withoutKey/*<K, V>*/(m/*: ReadonlyMap<K, V>*/, key/*: K*/) {
  const result = new Map(m);
  result.delete(key);
  return result;
}
// Scalar objects are immutable and reduced. Keep insertion order and use
// the reduced fraction for key identity, including at the JS module boundary.
class RationalSet extends Set/*<rat>*/ {
  #index = new Map/*<string, rat>*/();
  constructor(values/*: Iterable<rat>*/ = []) {
    super();
    for (const x of values) this.add(x);
  }
  add(x/*: rat*/) {
    if (!isScalar(x) || x.kind !== "rat") throw new TypeError("InvalidArguments");
    const k = x.n + "/" + x.d;
    if (!this.#index.has(k)) {
      this.#index.set(k, x);
      super.add(x);
    }
    return this;
  }
  has(x/*: rat*/) {
    return isScalar(x) && x.kind === "rat" && this.#index.has(x.n + "/" + x.d);
  }
  delete(x/*: rat*/) {
    if (!this.has(x)) return false;
    const k = x.n + "/" + x.d;
    const item = this.#index.get(k)/* !*/;
    this.#index.delete(k);
    return super.delete(item);
  }
  clear() { super.clear(); this.#index.clear(); }
}
function withoutRational(s/*: ReadonlySet<rat>*/, item/*: rat*/) {
  const result = new RationalSet(s);
  result.delete(item);
  return result;
}
function withoutItem/*<T>*/(s/*: ReadonlySet<T>*/, item/*: T*/) {
  const result = new Set(s);
  result.delete(item);
  return result;
}
const tuples = new WeakMap/*<object,string>*/();
function namedTuple/*<T extends unknown[]>*/(names/*: string*/, ...items/*: T*/) {
  tuples.set(items, names);
  return Object.freeze(items);
}
function tuple/*<T extends unknown[]>*/(...items/*: T*/) {
  return namedTuple("", ...items);
}
function partition/*<T>*/(xs/*: readonly T[]*/, predicate/*: (x: T) => boolean*/) {
  const yes/*: T[]*/ = [], no/*: T[]*/ = [];
  for (const x of xs) (predicate(x) ? yes : no).push(x);
  return tuple(Object.freeze(yes), Object.freeze(no));
}
function findItem/*<T>*/(xs/*: readonly T[]*/, predicate/*: (x: T) => boolean*/)/*: Option<T>*/ {
  for (const x of xs) if (predicate(x)) return some(x);
  return none();
}
/*type IntRange = {readonly start: bigint, readonly stop: bigint, readonly step: bigint};*/
function makeRange(start/*: bigint*/, stop/*: bigint*/, step/*: bigint*/ = 1n) {
  return Object.freeze({start, stop, step});
}
function isRange(x/*: unknown*/)/*: x is IntRange*/ {
  return !!x && typeof x === "object" && "start" in x && typeof x.start === "bigint" &&
    "stop" in x && typeof x.stop === "bigint" && "step" in x && typeof x.step === "bigint" && x.step !== 0n;
}
function rangeLength(r/*: IntRange*/) {
  const d = r.stop - r.start;
  if (r.step > 0n ? d <= 0n : d >= 0n) return 0n;
  return (d - (r.step > 0n ? 1n : -1n)) / r.step + 1n;
}
function rangeSum(r/*: IntRange*/) {
  const n = rangeLength(r);
  return n * (2n * r.start + (n - 1n) * r.step) / 2n;
}
function rangeStep(r/*: IntRange*/, n/*: bigint*/) {
  if (n <= 0n) throw new Error("DomainError");
  return makeRange(r.start, r.start + rangeLength(r) * r.step, r.step * n);
}
function reverseRange(r/*: IntRange*/) {
  return makeRange(r.start + (rangeLength(r) - 1n) * r.step, r.start - r.step, -r.step);
}
function rangeHas(r/*: IntRange*/, n/*: bigint*/) {
  const delta = n - r.start;
  return delta % r.step === 0n && delta / r.step >= 0n && delta / r.step < rangeLength(r);
}
function rangeArray(r/*: IntRange*/) {
  const n = rangeLength(r);
  if (n > 0xffffffffn) throw new Error("Overflow");
  return Array.from({length: Number(n)}, (_, i) => r.start + BigInt(i) * r.step);
}
function compareKey(a/*: string | bigint*/, b/*: string | bigint*/) {
  if (typeof a === "string" && typeof b === "string") return compareText(a, b);
  return a < b ? -1 : a > b ? 1 : 0;
}
function sortItems/*<T>*/(xs/*: readonly T[]*/, key/*: (x: T) => string | bigint*/, desc/*: boolean*/) {
  const pairs = xs.map(x => ({x, k: key(x)}));
  pairs.sort((a, b) => (desc ? -1 : 1) * compareKey(a.k, b.k));
  return pairs.map(p => p.x);
}
function extreme/*<T extends string | bigint>*/(xs/*: readonly T[]*/, high/*: boolean*/)/*: Option<T>*/ {
  if (!xs.length) return none();
  let best = xs[0];
  for (const x of xs) if (compareKey(x, best) * (high ? 1 : -1) > 0) best = x;
  return some(best);
}
function uniqueItems/*<T, K>*/(xs/*: readonly T[]*/, key/*: (x: T) => K*/) {
  const seen = new Set/*<K>*/();
  return xs.filter(x => {
    const k = key(x);
    if (seen.has(k)) return false;
    if (k && typeof k === "object") for (const old of seen) if (same(old, k)) return false;
    seen.add(k);
    return true;
  });
}
function groupItems/*<T, K>*/(xs/*: readonly T[]*/, key/*: (x: T) => K*/) {
  const groups = new Map/*<K, T[]>*/();
  for (const x of xs) {
    const k = key(x), bucket = groups.get(k);
    if (bucket) bucket.push(x);
    else groups.set(k, [x]);
  }
  return groups;
}
function countItems/*<T, K>*/(xs/*: readonly T[]*/, key/*: (x: T) => K*/) {
  const counts = new Map/*<K, bigint>*/();
  for (const x of xs) {
    const k = key(x);
    counts.set(k, (counts.get(k) ?? 0n) + 1n);
  }
  return counts;
}
function same(a/*: unknown*/, b/*: unknown*/, strict = false)/*: boolean*/ {
  if (a === b) return true;
  if ((isScalar(a) || isScalar(b)) && (isScalar(a) || typeof a === "bigint")
      && (isScalar(b) || typeof b === "bigint")) return numberTest(strict ? "===" : "==",a,b);
  if (isRange(a) && isRange(b)) {
    const n = rangeLength(a);
    return n === rangeLength(b) && (!n || (a.start === b.start && (n === 1n || a.step === b.step)));
  }
  if (a && b && typeof a === "object" && typeof b === "object" && jsonParts.has(a) && jsonParts.has(b))
    return sameJson(a, b);
  /*CLASS_EQUALITY*/
  if (a instanceof Map && b instanceof Map) {
    if (a.size !== b.size) return false;
    for (const [k, v] of a) if (!b.has(k) || !same(v, b.get(k), strict)) return false;
    return true;
  }
  if (a instanceof Set && b instanceof Set) {
    if (a.size !== b.size) return false;
    if ((a instanceof RationalSet) !== (b instanceof RationalSet)) {
      if (strict) return !a.size;
      const [numbers, fractions] = a instanceof RationalSet ? [b, a] : [a, b];
      for (const x of numbers)
        if (typeof x !== "bigint" || !fractions.has(makeNumber("rat", x))) return false;
      return true;
    }
    for (const x of a) if (!b.has(x)) return false;
    return true;
  }
  if (Array.isArray(a) && Array.isArray(b))
    return tuples.get(a) === tuples.get(b) && a.length === b.length && a.every((x, i) => same(x, b[i], strict));
  if (a && b && typeof a === "object" && typeof b === "object" && "tag" in a && "tag" in b)
    return a.tag === b.tag && (a.tag === "None" || ("value" in a && "value" in b && same(a.value, b.value, strict)));
  return false;
}
function inputValue(v/*: unknown*/, shape/*: Shape*/)/*: unknown*/ {
  if (typeof shape === "string") {
    if (shape === "IntRange" && isRange(v)) return makeRange(v.start, v.stop, v.step);
    if (isScalar(v) && v.kind === shape) return v;
    /*LIBRARY_NUMBER*/
    if (isStd(v) && "U"+v.tag === shape) return v;
    if (v && typeof v === "object" && tasks.has(v) &&
        (shape === "UTask" || (shape === "URunning" && tasks.get(v)))) return v;
    if (shape === "Failure" && typeof v === "string" && faultNames.has(v)) return v;
    if (typeof v === shape) return v;
    if (shape === "Json" && v && typeof v === "object" && jsonParts.has(v)) return v;
    if (shape === "None" && v && typeof v === "object" && "tag" in v && v.tag === "None") return none();
  } else {
    const [kind, ...args] = shape;
    if ((kind === "Sequence" || kind === "Stream") && v && typeof v === "object"
        && pipelines.get(v)?.key === JSON.stringify(shape)) return v;
    /*CLASS_INPUT*/
    if (kind === "Result" && v && typeof v === "object" && "tag" in v && "value" in v) {
      if (v.tag === "Ok") return ok(inputValue(v.value, args[0]));
      if (v.tag === "Err") return err(inputValue(v.value, args[1]));
    }
    if (kind === "Map" && v instanceof Map) {
      const out = new Map();
      for (const [k, x] of v) out.set(inputValue(k, args[0]), inputValue(x, args[1]));
      return out;
    }
    if (kind === "Set" && v instanceof Set) {
      const items = Array.from(v, x => inputValue(x, args[0]));
      return args[0] === "rat" ? new RationalSet(items/* as rat[]*/) : new Set(items);
    }
    if (kind === "Option" && v && typeof v === "object" && "tag" in v) {
      if (v.tag === "None") return none();
      if (v.tag === "Some" && "value" in v) return some(inputValue(v.value, args[0]));
    }
    if (kind === "Array" && Array.isArray(v)) return Object.freeze(Array.from(v, x => inputValue(x, args[0])));
    if (typeof kind === "string" && (kind === "Tuple" || kind.startsWith("Tuple:"))
        && Array.isArray(v) && v.length === args.length)
      return namedTuple(kind.slice(6), ...args.map((arg, i) => inputValue(v[i], arg)));
  }
  throw new TypeError("InvalidArguments");
}
function checked/*<T>*/(v/*: T*/, shape/*: Shape*/)/*: T*/ {
  return inputValue(v, shape)/* as T*/;
}
function showItem(v/*: unknown*/)/*: string*/ {
  return typeof v === "string" ? quoteText(v) : formatValue(v);
}
export function formatValue(v/*: unknown*/)/*: string*/ {
  /*CLASS_DISPLAY*/
  if (isStd(v)) return stdText(v);
  if (v && typeof v === "object" && tasks.has(v)) return tasks.get(v) ? "<Running>" : "<Task>";
  if (isScalar(v)) return numberText(v);
  if (v && typeof v === "object" && jsonParts.has(v)) return jsonText(v);
  if (v && typeof v === "object" && pipelines.has(v)) return "<lazy>";
  if (isRange(v)) return "range(" + v.start + ", " + v.stop + (v.step === 1n ? "" : ", " + v.step) + ")";
  if (v instanceof Map)
    return "Map{" + Array.from(v, ([k, x]) => showItem(k) + ": " + showItem(x)).join(", ") + "}";
  if (v instanceof Set) return "Set{" + Array.from(v, showItem).join(", ") + "}";
  if (Array.isArray(v)) {
    if (tuples.has(v)) return "(" + v.map(formatValue).join(", ") + ")";
    return "[" + v.map(showItem).join(", ") + "]";
  }
  if (v && typeof v === "object" && "tag" in v) {
    if ((v.tag === "Some" || v.tag === "Ok" || v.tag === "Err") && "value" in v) return v.tag + "(" + formatValue(v.value) + ")";
    if (v.tag === "None") return "None";
  }
  return String(v);
}
function formatText(s/*: string*/, ...args/*: unknown[]*/) {
  return s.replace(/\{\{|\}\}|\{([0-9]+)\}|[{}]/g, (m/*: string*/, i/*: string*/) => {
    if (m === "{{" || m === "}}") return m[0];
    if (i === undefined || Number(i) >= args.length) throw new Error("FormatError");
    return formatValue(args[Number(i)]);
  });
}
function trimText(text/*: string*/) {
  const ws = /[\p{White_Space}\x1c-\x1f]/u;
  let lo = 0, hi = text.length;
  while (lo < hi && ws.test(text[lo])) lo++;
  while (lo < hi && ws.test(text[hi-1])) hi--;
  return text.slice(lo, hi);
}
function integerOption(text/*: string*/)/*: Option<bigint>*/ {
  const s = trimText(text);
  return /^[+-]?[0-9]+$/.test(s) ? some(BigInt(s)) : none();
}
function optionMap/*<T, U>*/(v/*: Option<T>*/, f/*: (x: T) => U*/)/*: Option<U>*/ {
  return v.tag === "Some" ? some(f(v.value)) : none();
}
function optionBind/*<T, U>*/(v/*: Option<T>*/, f/*: (x: T) => Option<U>*/)/*: Option<U>*/ {
  return v.tag === "Some" ? f(v.value) : none();
}
function optionFilter/*<T>*/(v/*: Option<T>*/, f/*: (x: T) => boolean*/)/*: Option<T>*/ {
  return v.tag === "Some" && f(v.value) ? v : none();
}
function safeGet/*<T>*/(a/*: readonly T[]*/, i/*: bigint*/)/*: Option<T>*/ {
  const n = BigInt(a.length);
  return -n <= i && i < n ? some(element(a, i)) : none();
}
function windows/*<T>*/(a/*: readonly T[]*/, size/*: bigint*/, step/*: bigint*/, partial/*: boolean*/) {
  if (size <= 0n || step <= 0n) throw Error("DomainError");
  const out = [];
  for (let i = 0; i < a.length && (partial || i + Number(size) <= a.length); i += Number(step))
    out.push(a.slice(i, i + Number(size)));
  return out;
}
function gcdInt(a/*: bigint*/, b/*: bigint*/) {
  while (b !== 0n) [a, b] = [b, a % b];
  return a < 0n ? -a : a;
}
function lcmInt(a/*: bigint*/, b/*: bigint*/) {
  const v = a && b ? (a / gcdInt(a, b)) * b : 0n;
  return v < 0n ? -v : v;
}
function factorialInt(n/*: bigint*/) {
  if (n < 0n) throw Error("DomainError");
  let result = 1n;
  for (let i = 2n; i <= n; ++i) result *= i;
  return result;
}
function arrayIndex(length/*: number*/, i/*: bigint*/) {
  const k = i < 0n ? BigInt(length) + i : i;
  if (k < 0n || k >= BigInt(length)) throw new Error("IndexOutOfBounds");
  return Number(k);
}
function element/*<T>*/(a/*: readonly T[]*/, i/*: bigint*/) {
  return a[arrayIndex(a.length, i)];
}
function updatedAll/*<T>*/(a/*: readonly T[]*/, indices/*: readonly bigint[]*/, value/*: T*/) {
  const result = a.slice();
  for (const i of indices) result[arrayIndex(a.length, i)] = value;
  return result;
}
function substring(s/*: string*/, i/*: bigint*/, j/*: bigint*/) {
  const a = [...s];
  if (i < 0n || i > j || j > BigInt(a.length)) throw new Error("IndexOutOfBounds");
  return a.slice(Number(i), Number(j)).join("");
}
function splitLines(s/*: string*/) {
  const a = s.split(/\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]/);
  if (!a[a.length - 1]) a.pop();
  return a;
}
function position(s/*: string*/, sub/*: string*/) {
  const i = s.indexOf(sub);
  return i < 0 ? -1n : BigInt([...s.slice(0, i)].length);
}
function textRepeat(s/*: string*/, n/*: bigint*/) {
  if (n < 0n || n * BigInt([...s].length) > 4194304n) throw new Error("DomainError");
  return s ? s.repeat(Number(n)) : "";
}
function padText(s/*: string*/, n/*: bigint*/, fill/*: string*/, start/*: boolean*/) {
  if (n < 0n || n > 4194304n || !fill) throw new Error("DomainError");
  const len = Math.max(0, Number(n) - [...s].length), chars = [...fill];
  const pad = fill.repeat(Math.floor(len / chars.length)) + chars.slice(0, len % chars.length).join("");
  return start ? pad + s : s + pad;
}
function replaceRange(s/*: string*/, i/*: bigint*/, j/*: bigint*/, replacement/*: string*/) {
  const a = [...s];
  if (i < 0n || i > j || j > BigInt(a.length)) throw new Error("IndexOutOfBounds");
  return a.slice(0, Number(i)).join("") + replacement + a.slice(Number(j)).join("");
}
function replaceFirst(s/*: string*/, from/*: string*/, to/*: string*/) {
  return s.replace(from, () => to);
}
function replaceText(s/*: string*/, from/*: string*/, to/*: string*/) {
  if (from) return s.split(from).join(to);
  return s ? to + [...s].join(to) + to : to;
}
function compareText(a/*: string*/, b/*: string*/) {
  const x = [...a], y = [...b];
  for (let i = 0; i < Math.min(x.length, y.length); i++) {
    if (x[i] !== y[i]) return (x[i].codePointAt(0) ?? 0) - (y[i].codePointAt(0) ?? 0);
  }
  return x.length - y.length;
}
function prefix/*<T>*/(a/*: readonly T[]*/, keep/*: (v: T) => boolean*/, drop/*: boolean*/) {
  let n = 0;
  while (n < a.length && keep(a[n])) n++;
  return drop ? a.slice(n) : a.slice(0, n);
}
function scan/*<T, U>*/(a/*: readonly T[]*/, seed/*: U*/, step/*: (acc: U, x: T) => U*/) {
  const out/*: U[]*/ = [seed];
  for (const x of a) out.push(step(out[out.length - 1], x));
  return out;
}
'''


CLASS_EQUALITY = """
  if (a && b && typeof a === "object" && typeof b === "object") {
    const x = instances.get(a), y = instances.get(b);
    if (x || y) return !!x && !!y && x.kind.replace(/<.*>/, "") === y.kind.replace(/<.*>/, "") && same(x.slots, y.slots, strict);
  }"""
CLASS_DISPLAY = """
  if (v && typeof v === "object") {
    const stored = instances.get(v);
    if (stored && stored.kind.startsWith("@distinct::")) return formatValue(stored.slots[0]);
    if (stored && stored.kind.includes("$")) {
      const tag = stored.kind.split("$")[1];
      return tag + (stored.slots.length ? "(" + stored.slots.map(formatValue).join(", ") + ")" : "");
    }
    if (stored) return "<" + stored.kind.slice(1).split("<", 1)[0] + ">";
  }"""


def npm_helpers(typed):
    source = r"""
function npmPromise/*<T>*/(value/*: Promise<T>*/) {
  if (!value || typeof value.then !== "function") throw new TypeError("InvalidNpmPromise");
  return value;
}
function npmRecord/*<T>*/(value/*: unknown*/, keys/*: string[]*/, shape/*: Shape*/)/*: T*/ {
  if (!value || typeof value !== "object" || Array.isArray(value))
    throw new TypeError("InvalidNpmRecord");
  const slots = keys.map(key => {
    const p = Object.getOwnPropertyDescriptor(value, key);
    if (!p || !("value" in p)) throw new TypeError("InvalidNpmRecord");
    return p.value;
  });
  return inputValue(slots, shape)/* as T*/;
}
function npmIndex(n/*: bigint*/) {
  const index = Number(n);
  if (!Number.isSafeInteger(index)) throw new RangeError("Overflow");
  return index;
}
function npmOption/*<T>*/(value/*: T | undefined*/, shape/*: Shape*/)/*: Option<T>*/ {
  return value === undefined ? none() : some(checked(value, shape));
}
"""
    return re.sub(r"/\*(.*?)\*/", r"\1" if typed else "", source)


def helpers(typed, classes=False, *, public=True, library=False, precision=34, ops=()):
    import web_numeric
    if type(precision) is not int or not 1 <= precision <= 10000:
        raise ValueError("invalid numeric precision")
    numbers = web_numeric.HELPERS.replace("NUMBER_PRECISION", f"{precision}n")
    if not public:
        numbers = numbers.replace("export function makeNumber", "function makeNumber")
    import web_std
    if "intText" in ops:
        numbers += web_numeric.integer_parser()
    source = (CLASS_HELPERS if classes else "") + numbers + HELPERS + web_std.HELPERS
    if not public:
        source = source.replace("export function formatValue", "function formatValue")
    # A standalone library exposes no makeNumber factory. Reconstruct a number
    # from the public structural TS type, including elements nested in arrays.
    source = source.replace("/*LIBRARY_NUMBER*/", """
    if ((shape === "rat" || shape === "real" || shape === "f32" || shape === "f64")
        && v && typeof v === "object" && "kind" in v && v.kind === shape
        && "n" in v && typeof v.n === "bigint" && "d" in v && typeof v.d === "bigint")
      return makeNumber(shape, v.n, v.d);""".strip() if library else "")
    source = source.replace("/*CLASS_INPUT*/", """
    if (kind === "Instance" && v && typeof v === "object") {
      const entry = instances.get(v);
      if (entry && args.includes(entry.kind)) return v;
    }""".strip() if classes else "")
    source = source.replace("/*CLASS_EQUALITY*/", CLASS_EQUALITY.strip() if classes else "")
    source = source.replace("/*MEMO_INSTANCES*/", CLASS_EQUALITY.strip().replace("same(", "memoSame(").replace(", strict)", ")") if classes else "")
    source = source.replace("/*CLASS_DISPLAY*/", CLASS_DISPLAY.strip() if classes else "")
    return re.sub(r"/\*(.*?)\*/", r"\1" if typed else "", source)


def callback(op, args, result=None):
    fn, seq, *rest = args
    params = "x"
    inputs = "x"
    if op in ("fold", "scan"):
        seed = rest.pop(0)
        params = inputs = "acc, x"
    elif op == "mapIndexed":
        params, inputs = "x, i", "BigInt(i), x"
    closed = "".join(f", r{r}" for r in rest)
    call = f"f{fn}(depth + 1, {inputs}{closed})"
    arrow = f"({params}) => {call}"
    if op.startswith("result."):
        helper = {"result.map": "mapResult", "result.flatMap": "bindResult", "result.mapError": "mapError"}[op]
        return f"{helper}(r{seq}, {arrow})"
    if op.startswith("option."):
        helper = {"option.map": "optionMap", "option.flatMap": "optionBind", "option.filter": "optionFilter"}[op]
        return f"{helper}(r{seq}, {arrow})"
    if op in ("sortedBy", "sortedByDescending"):
        return f"sortItems(r{seq}, {arrow}, {str(op.endswith('Descending')).lower()})"
    if op in ("uniqueBy", "groupBy", "countBy"):
        helper = {"uniqueBy": "uniqueItems", "groupBy": "groupItems", "countBy": "countItems"}[op]
        return f"{helper}(r{seq}, {arrow})"
    if op == "sumOf":
        if result and result != "int":
            return f'r{seq}.reduce((n, x) => numberOp("{result}", "+", n, {call}), makeNumber("{result}",0n))'
        return f"r{seq}.reduce((n, x) => n + {call}, 0n)"
    if op in ("find", "partition"):
        helper = "findItem" if op == "find" else "partition"
        return f"{helper}(r{seq}, {arrow})"
    if op == "fold":
        return f"r{seq}.reduce({arrow}, r{seed})"
    if op == "scan":
        return f"scan(r{seq}, r{seed}, {arrow})"
    if op in ("takeWhile", "dropWhile"):
        return f"prefix(r{seq}, {arrow}, {str(op == 'dropWhile').lower()})"
    if op == "count":
        return f"r{seq}.reduce((n, x) => n + ({call} ? 1n : 0n), 0n)"
    method = {"all": "every", "any": "some", "mapIndexed": "map"}.get(op, op)
    return f"r{seq}.{method}({arrow})"


def expression(op, args, types, result=None):
    if op == "none":
        return "none()"
    if op in ("newMap", "newSet"):
        constructor = "RationalSet" if args[0] == "Set<rat>" else op[3:]
        return f"new {constructor}(" + (f"r{args[1]}" if len(args) > 1 else "") + ")"
    if op == "field":
        return f"r{args[0]}[{args[1]}]"
    if op == "tuple":
        return "tuple(" + ", ".join(f"r{r}" for r in args) + ")"
    if op in CALLBACKS:
        return callback(op, args, result)
    if op == "array":
        return "[" + ", ".join(("..." if spread else "") + f"r{r}" for spread, r in args[1:]) + "]"
    regs = [f"r{r}" for r in args]
    if op == "concat":
        return " + ".join(regs) or '""'
    a, *rest = regs
    typ = types[args[0]]
    if op == "abs":
        if typ != "bigint":
            return f"{a}.n < 0n ? negNumber({a}) : {a}"
        return f"{a} < 0n ? -{a} : {a}"
    if op == "json.isNull":
        return f"jsonParts.get({a}) === null"
    if op.startswith("json.") or op in ("toJson", "parseJson"):
        helper = {"json.at": "jsonAt", "json.get": "jsonGet", "json.asString": "jsonString",
                  "json.asBool": "jsonBool", "json.asInt": "jsonInt", "json.asArray": "jsonArray"}.get(op, op)
        return f"{helper}({', '.join(regs)})"
    if op in ("result.isOk", "result.isErr"):
        return f'{a}.tag === "{op[9:]}"'
    if op in ("result.okValue", "result.errValue"):
        return f"{op[7:]}({a})"
    if op == "result.orElse":
        return f'{a}.tag === "Ok" ? {a}.value : {rest[0]}'
    if op == "toIntOrNone":
        return f"integerOption({a})"
    if op == "toString":
        return f"formatValue({a})"
    if op in ("gcd", "lcm", "factorial"):
        return f"{op}Int({', '.join(regs)})"
    if op in ("floor", "ceil", "round"):
        return a
    if op == "isNone":
        return f'{a}.tag === "None"'
    if op == "..":
        return f"makeRange({a}, {rest[0]} + 1n)"
    if op == "in" and types[args[1]] == "IntRange":
        return f"rangeHas({rest[0]}, {a})"
    if op.startswith("range."):
        if op == "range.isEmpty":
            return f"rangeLength({a}) === 0n"
        helper = {"sum": "rangeSum", "length": "rangeLength", "size": "rangeLength", "step": "rangeStep",
                  "contains": "rangeHas", "reversed": "reverseRange", "toArray": "rangeArray"}[op[6:]]
        return f"{helper}({', '.join(regs)})"
    if op.startswith("array."):
        method = op[6:]
        if method in ("first", "last", "get"):
            i = rest[0] if rest else "0n" if method == "first" else "-1n"
            return f"safeGet({a}, {i})"
        if method == "zip":
            return f"{a}.slice(0, {rest[0]}.length).map((x, i) => tuple(x, {rest[0]}[i]))"
        if method == "unzip":
            return f"tuple({a}.map(p => p[0]), {a}.map(p => p[1]))"
        if method in ("chunked", "windowed"):
            step = rest[0] if method == "chunked" else rest[1] if len(rest) > 1 else "1n"
            return f"windows({a}, {rest[0]}, {step}, {str(method == 'chunked').lower()})"
        if method in ("sorted", "sortedDescending"):
            return f"sortItems({a}, x => x, {str(method.endswith('Descending')).lower()})"
        if method in ("minOrNone", "maxOrNone"):
            return f"extreme({a}, {str(method == 'maxOrNone').lower()})"
        if method in ("unique", "frequencies"):
            helper = "uniqueItems" if method == "unique" else "countItems"
            return f"{helper}({a}, x => x)"
        if method in ("sum", "product"):
            return f"{a}.reduce((n, x) => n + x, 0n)" if method == "sum" else f"{a}.reduce((n, x) => n * x, 1n)"
        if method in ("length", "size"):
            return f"BigInt({a}.length)"
        if method == "isEmpty":
            return f"{a}.length === 0"
        if method == "indices":
            return f"{a}.map((_, i) => BigInt(i))"
        if method == "reversed":
            return f"{a}.slice().reverse()"
        x = rest[0]
        if method == "contains":
            return f"{a}.some(v => same(v, {x}))"
        if method == "indexOf":
            return f"BigInt({a}.findIndex(v => same(v, {x})))"
        if method == "append":
            return f"[...{a}, {x}]"
        if method == "prepend":
            return f"[{x}, ...{a}]"
        if method == "concat":
            return f"[...{a}, ...{x}]"
        if method == "slice":
            return f"{a}.slice(Number({x}), Number({rest[1]}))"
        if method in ("take", "drop"):
            n = f"Math.max(0, Number({x}))"
            return f"{a}.slice(0, {n})" if method == "take" else f"{a}.slice({n})"
        if method in ("updated", "updatedAll"):
            indices = f"[{x}]" if method == "updated" else x
            return f"updatedAll({a}, {indices}, {rest[1]})"
        raise ValueError("unknown array operation")
    if op == "index":
        seq = f"[...{a}]" if typ == "string" else a
        return f"element({seq}, {rest[0]})"
    if op in ("==", "!=", "===", "!==") and typ not in ("bigint", "string", "boolean"):
        return ("!" if op.startswith("!") else "") + f"same({a}, {rest[0]}, {str(len(op) == 3).lower()})"
    if op in ("some", "unwrap", "orElse"):
        return ("fallback" if op == "orElse" else op) + "(" + ", ".join(regs) + ")"
    if op == "isSome":
        if typ == '{readonly tag: "None"}':
            return "false"
        return f'{a}.tag === "Some"'
    if op == "in":
        if types[args[1]].startswith(("ReadonlyMap", "ReadonlySet")):
            return f"{rest[0]}.has({a})"
        if types[args[1]].startswith(("readonly ", "ReadonlyArray<")):
            return f"{rest[0]}.some(x => same(x, {a}))"
        return f"{rest[0]}.includes({a})"
    if typ.startswith(("ReadonlyMap", "ReadonlySet")):
        if op == "size":
            return f"BigInt({a}.size)"
        if op == "isEmpty":
            return f"{a}.size === 0"
        if op in ("keys", "values", "toArray"):
            method = "keys" if op == "keys" else "values"
            return f"Array.from({a}.{method}())"
        if op == "entries":
            return f"Array.from({a}, ([k, v]) => tuple(k, v))"
        if op == "get":
            return f"lookup({a}, {rest[0]})"
        if op == "contains":
            return f"{a}.has({rest[0]})"
        if op == "put":
            return f"new Map({a}).set({rest[0]}, {rest[1]})"
        constructor = "RationalSet" if result == "Set<rat>" else "Set"
        if op == "add":
            return f"new {constructor}({a}).add({rest[0]})"
        if op == "remove":
            fn = "withoutKey" if typ.startswith("ReadonlyMap") else (
                "withoutRational" if result == "Set<rat>" else "withoutItem")
            return f"{fn}({a}, {rest[0]})"
        if op == "union":
            return f"new {constructor}([...{a}, ...{rest[0]}])"
        if op in ("intersection", "difference"):
            negate = "!" if op == "difference" else ""
            return f"new {constructor}([...{a}].filter(x => {negate}{rest[0]}.has(x)))"
    if op in ("<", ">", "<=", ">=") and typ == "string":
        return f"compareText({a}, {rest[0]}) {op} 0"
    if op in ("padStart", "padEnd"):
        start = "true" if op == "padStart" else "false"
        return f"padText({', '.join(regs)}, {start})"
    helper = {"repeat": "textRepeat", "replaceFirst": "replaceFirst", "replaceRange": "replaceRange",
              "format": "formatText", "display": "formatValue", "lines": "splitLines",
              "replace": "replaceText", "indexOf": "position", "substring": "substring"}.get(op)
    if helper:
        return f"{helper}({', '.join(regs)})"
    if op == "length":
        return f"BigInt([...{a}].length)"
    if op == "chars":
        return f"[...{a}]"
    if op == "trim":
        return f"trimText({a})"
    if op == "isEmpty":
        return f"{a}.length === 0"
    if op == "split":
        return f"{rest[0]} ? {a}.split({rest[0]}) : [...{a}]"
    if op in ("upper", "lower", "contains", "startsWith", "endsWith", "join"):
        method = {"lower": "toLowerCase", "upper": "toUpperCase", "contains": "includes"}.get(op, op)
        return f"{a}.{method}({', '.join(rest)})"
    return None


def worker_helpers(typed, quoted_source):
    source = r"""
async function parallelValues/*<T, U>*/(xs/*: readonly T[]*/, id/*: number*/, depth/*: number*/,
    closed/*: unknown[]*/, filter/*: boolean*/, fallback/*: () => readonly U[]*/)/*: Promise<readonly U[]>*/ {
  if (xs.length < 2 || typeof Worker === "undefined") return fallback();
  const workers/*: Worker[]*/ = [];
  let url = "";
  const count = Math.min(4, xs.length);
  /*type Part = {out: U[], error?: string};*/
  let parts/*: Part[]*/;
  try {
    url = URL.createObjectURL(new Blob([workerSource], {type: "text/javascript"}));
    parts = await Promise.all(Array.from({length: count}, (_, i) => new Promise/*<Part>*/((resolve, reject) => {
      const w = new Worker(url);
      workers.push(w);
      w.onmessage = event => resolve(event.data);
      w.onerror = event => { event.preventDefault(); reject(); };
      w.onmessageerror = () => reject();
      const start = Math.floor(i * xs.length / count);
      const end = Math.floor((i + 1) * xs.length / count);
      w.postMessage({id, depth, xs: xs.slice(start, end), closed});
    })));
  } catch {
    // Worker startup or structured clone was denied by the host.
    return fallback();
  } finally {
    for (const w of workers) w.terminate();
    if (url) URL.revokeObjectURL(url);
  }
  // Promise.all preserves chunk order. Surface the first program fault in input order.
  const results = parts.flatMap(part => {
    if (part.error !== undefined) throw new Error(part.error);
    return part.out;
  });
  return filter ? xs.filter((_, i) => Boolean(results[i]))/* as unknown as U[]*/ : results;
}
"""
    return "const workerSource = " + quoted_source + ";\n" + re.sub(r"/\*(.*?)\*/", r"\1" if typed else "", source)
