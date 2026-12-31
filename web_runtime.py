"""ES2020 helpers and expressions for the Web IR. Type annotations are optional."""
import re

from web_ops import CALLBACKS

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
  if (a instanceof Map && b instanceof Map || a instanceof Set && b instanceof Set)
    return memoSame([...a], [...b]);
  if (Array.isArray(a) && Array.isArray(b))
    return a.length === b.length && a.every((x, i) => memoSame(x, b[i]));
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
function withoutItem/*<T>*/(s/*: ReadonlySet<T>*/, item/*: T*/) {
  const result = new Set(s);
  result.delete(item);
  return result;
}
const tuples = new WeakSet/*<object>*/();
function tuple/*<T extends unknown[]>*/(...items/*: T*/) {
  tuples.add(items);
  return Object.freeze(items);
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
    if (Array.isArray(k)) for (const old of seen) if (same(old, k)) return false;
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
function same(a/*: unknown*/, b/*: unknown*/)/*: boolean*/ {
  if (a === b) return true;
  if (isRange(a) && isRange(b)) {
    const n = rangeLength(a);
    return n === rangeLength(b) && (!n || (a.start === b.start && (n === 1n || a.step === b.step)));
  }
  /*CLASS_EQUALITY*/
  if (a instanceof Map && b instanceof Map) {
    if (a.size !== b.size) return false;
    for (const [k, v] of a) if (!b.has(k) || !same(v, b.get(k))) return false;
    return true;
  }
  if (a instanceof Set && b instanceof Set) {
    if (a.size !== b.size) return false;
    for (const x of a) if (!b.has(x)) return false;
    return true;
  }
  if (Array.isArray(a) && Array.isArray(b))
    return a.length === b.length && a.every((x, i) => same(x, b[i]));
  if (a && b && typeof a === "object" && typeof b === "object" && "tag" in a && "tag" in b)
    return a.tag === b.tag && (a.tag === "None" || ("value" in a && "value" in b && same(a.value, b.value)));
  return false;
}
function inputValue(v/*: unknown*/, shape/*: Shape*/)/*: unknown*/ {
  if (typeof shape === "string") {
    if (shape === "IntRange" && isRange(v)) return makeRange(v.start, v.stop, v.step);
    if (typeof v === shape) return v;
    if (shape === "None" && v && typeof v === "object" && "tag" in v && v.tag === "None") return none();
  } else {
    const [kind, ...args] = shape;
    if ((kind === "Sequence" || kind === "Stream") && v && typeof v === "object"
        && pipelines.get(v)?.key === JSON.stringify(shape)) return v;
    if (kind === "Map" && v instanceof Map) {
      const out = new Map();
      for (const [k, x] of v) out.set(inputValue(k, args[0]), inputValue(x, args[1]));
      return out;
    }
    if (kind === "Set" && v instanceof Set) return new Set(Array.from(v, x => inputValue(x, args[0])));
    if (kind === "Option" && v && typeof v === "object" && "tag" in v) {
      if (v.tag === "None") return none();
      if (v.tag === "Some" && "value" in v) return some(inputValue(v.value, args[0]));
    }
    if (kind === "Array" && Array.isArray(v)) return Object.freeze(Array.from(v, x => inputValue(x, args[0])));
    if (kind === "Tuple" && Array.isArray(v) && v.length === args.length)
      return tuple(...args.map((arg, i) => inputValue(v[i], arg)));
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
    if (v.tag === "Some" && "value" in v) return "Some(" + formatValue(v.value) + ")";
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
function integerOption(text/*: string*/)/*: Option<bigint>*/ {
  const s = text.replace(/^[\p{White_Space}\u001c-\u001f]+|[\p{White_Space}\u001c-\u001f]+$/gu, "");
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
    if (x || y) return !!x && !!y && x.kind === y.kind && same(x.slots, y.slots);
  }"""
CLASS_DISPLAY = """
  if (v && typeof v === "object") {
    const stored = instances.get(v);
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


def helpers(typed, classes=False, *, public=True):
    source = (CLASS_HELPERS if classes else "") + HELPERS
    if not public:
        source = source.replace("export function formatValue", "function formatValue")
    source = source.replace("/*CLASS_EQUALITY*/", CLASS_EQUALITY.strip() if classes else "")
    source = source.replace("/*MEMO_INSTANCES*/", CLASS_EQUALITY.strip().replace("same(", "memoSame(") if classes else "")
    source = source.replace("/*CLASS_DISPLAY*/", CLASS_DISPLAY.strip() if classes else "")
    return re.sub(r"/\*(.*?)\*/", r"\1" if typed else "", source)


def callback(op, args):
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
    if op.startswith("option."):
        helper = {"option.map": "optionMap", "option.flatMap": "optionBind", "option.filter": "optionFilter"}[op]
        return f"{helper}(r{seq}, {arrow})"
    if op in ("sortedBy", "sortedByDescending"):
        return f"sortItems(r{seq}, {arrow}, {str(op.endswith('Descending')).lower()})"
    if op in ("uniqueBy", "groupBy", "countBy"):
        helper = {"uniqueBy": "uniqueItems", "groupBy": "groupItems", "countBy": "countItems"}[op]
        return f"{helper}(r{seq}, {arrow})"
    if op == "sumOf":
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


def expression(op, args, types):
    if op == "none":
        return "none()"
    if op in ("newMap", "newSet"):
        return f"new {op[3:]}(" + (f"r{args[1]}" if len(args) > 1 else "") + ")"
    if op == "field":
        return f"r{args[0]}[{args[1]}]"
    if op == "tuple":
        return "tuple(" + ", ".join(f"r{r}" for r in args) + ")"
    if op in CALLBACKS:
        return callback(op, args)
    if op == "array":
        return "[" + ", ".join(("..." if spread else "") + f"r{r}" for spread, r in args[1:]) + "]"
    regs = [f"r{r}" for r in args]
    if op == "concat":
        return " + ".join(regs) or '""'
    a, *rest = regs
    typ = types[args[0]]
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
        return ("!" if op.startswith("!") else "") + f"same({a}, {rest[0]})"
    if op in ("some", "unwrap", "orElse"):
        return ("fallback" if op == "orElse" else op) + "(" + ", ".join(regs) + ")"
    if op == "isSome":
        if typ == '{readonly tag: "None"}':
            return "false"
        return f'{a}.tag === "Some"'
    if op == "in":
        if types[args[1]].startswith(("ReadonlyMap", "ReadonlySet")):
            return f"{rest[0]}.has({a})"
        if typ.startswith(("readonly ", "ReadonlyArray<")):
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
        if op == "add":
            return f"new Set({a}).add({rest[0]})"
        if op == "remove":
            fn = "withoutKey" if typ.startswith("ReadonlyMap") else "withoutItem"
            return f"{fn}({a}, {rest[0]})"
        if op == "union":
            return f"new Set([...{a}, ...{rest[0]}])"
        if op in ("intersection", "difference"):
            negate = "!" if op == "difference" else ""
            return f"new Set([...{a}].filter(x => {negate}{rest[0]}.has(x)))"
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
        return a + r'.replace(/^[\p{White_Space}\x1c-\x1f]+|[\p{White_Space}\x1c-\x1f]+$/gu, "")'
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
