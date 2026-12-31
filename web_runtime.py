"""ES2020 helpers and expressions for the Web IR. Type annotations are optional."""
import re

from web_ops import CALLBACKS

# Only the delimited type fragments differ between the two module targets.
HELPERS = r'''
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
export function formatValue(v/*: unknown*/) {
  if (!Array.isArray(v)) return String(v);
  return "[" + v.map(x => typeof x === "string" ? quoteText(x) : String(x)).join(", ") + "]";
}
function formatText(s/*: string*/, ...args/*: unknown[]*/) {
  return s.replace(/\{\{|\}\}|\{([0-9]+)\}|[{}]/g, (m/*: string*/, i/*: string*/) => {
    if (m === "{{" || m === "}}") return m[0];
    if (i === undefined || Number(i) >= args.length) throw new Error("FormatError");
    return formatValue(args[Number(i)]);
  });
}
function element/*<T>*/(a/*: readonly T[]*/, i/*: bigint*/) {
  const k = i < 0n ? BigInt(a.length) + i : i;
  if (k < 0n || k >= BigInt(a.length)) throw new Error("IndexOutOfBounds");
  return a[Number(k)];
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


def helpers(typed):
    return re.sub(r"/\*(.*?)\*/", r"\1" if typed else "", HELPERS)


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
    if op in CALLBACKS:
        return callback(op, args)
    if op == "array":
        return "[" + ", ".join(("..." if spread else "") + f"r{r}" for spread, r in args[1:]) + "]"
    regs = [f"r{r}" for r in args]
    if op == "concat":
        return " + ".join(regs) or '""'
    a, *rest = regs
    typ = types[args[0]]
    if op == "index":
        seq = f"[...{a}]" if typ == "string" else a
        return f"element({seq}, {rest[0]})"
    if op == "in":
        return f"{rest[0]}.includes({a})"
    if op in ("==", "!=", "===", "!==") and typ.startswith("readonly"):
        b = rest[0]
        neg = "!" if op.startswith("!") else ""
        return f"{neg}({a}.length === {b}.length && {a}.every((x, i) => x === {b}[i]))"
    if op in ("<", ">", "<=", ">=") and typ == "string":
        return f"compareText({a}, {rest[0]}) {op} 0"
    helper = {"format": "formatText", "display": "formatValue", "lines": "splitLines",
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
