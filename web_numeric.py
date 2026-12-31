"""Web IR scalar arithmetic. Encode exact finite values as pairs of integers."""
import re
from ir_c import require, COMPARE

KINDS = ("real", "f64", "f32", "rat")
VALUES = KINDS + ("int",)
OPS = ("num", "convertNumber", "numberOp", "numberTest", "numberNeg", "sqrt", "approxEqual")


def check(op, args, read):
    if op == "num":
        require(len(args) == 3 and args[0] in KINDS and all(isinstance(q, str) for q in args[1:])
                and re.fullmatch(r"-?[0-9]+", args[1]) and re.fullmatch(r"[1-9][0-9]*", args[2]),
                "number literal")
        return args[0]
    if op == "convertNumber":
        require(len(args) == 2 and args[0] in KINDS and read(args[1]) in VALUES, "number conversion")
        return args[0]
    if op in ("sqrt", "approxEqual", "numberNeg"):
        require(len(args) == (3 if op == "approxEqual" else 1) and all(read(r) in VALUES for r in args),
                "number arguments")
        return {"sqrt": "real", "approxEqual": "bool", "numberNeg": read(args[0])}[op]
    require(len(args) == 3 and all(read(r) in VALUES for r in args[1:]), "numeric operands")
    symbol, lhs, rhs = args
    if op == "numberTest":
        require(isinstance(symbol, str) and symbol in COMPARE, "numeric comparison")
        return "bool"
    types = (read(lhs), read(rhs))
    require(symbol in ("+", "-", "*", "/", "**") and (types != ("int", "int") or symbol in ("/", "**")),
            "numeric operator")
    return next((t for t in KINDS if t in types), "rat")


def emit(op, args, result):
    if op == "num":
        kind, n, d = args
        return f'makeNumber("{kind}", BigInt("{n}"), BigInt("{d}"))'
    if op == "convertNumber":
        return f'convertNumber("{args[0]}", r{args[1]})'
    if op == "numberTest":
        return f'numberTest("{args[0]}", r{args[1]}, r{args[2]})'
    if op == "numberOp":
        return f'numberOp("{result}", "{args[0]}", r{args[1]}, r{args[2]})'
    if op == "numberNeg":
        return f'-r{args[0]}' if result == "int" else f'negNumber(r{args[0]})'
    fn = "sqrtNumber" if op == "sqrt" else "approxNumber"
    return fn + "(" + ", ".join(f"r{r}" for r in args) + ")"


HELPERS = r'''
/*type NumericKind = "rat" | "real" | "f32" | "f64";*/
/*type Scalar<K extends NumericKind = NumericKind> = {readonly kind:K, readonly n:bigint, readonly d:bigint};*/
/*type rat = Scalar<"rat">;*/
/*type real = Scalar<"real">;*/
/*type f32 = Scalar<"f32">;*/
/*type f64 = Scalar<"f64">;*/
/*type Numeric = Scalar | bigint;*/
const numericValues = new WeakSet/*<object>*/();
function isScalar(v/*: unknown*/)/*: v is Scalar*/ {
  return typeof v === "object" && v !== null && numericValues.has(v);
}
function magnitude(n/*: bigint*/) { return n < 0n ? -n : n; }
function exponentOf(n/*: bigint*/, d/*: bigint*/, base/*: bigint*/) {
  const e = BigInt(n.toString(Number(base)).length - d.toString(Number(base)).length);
  return e - ((e < 0n ? n * base ** -e < d : n < d * base ** e) ? 1n : 0n);
}
function nearest(n/*: bigint*/, d/*: bigint*/) {
  const q = n / d, twice = 2n * (n % d);
  return q + (twice > d || (twice === d && q % 2n !== 0n) ? 1n : 0n);
}
export function makeNumber/*<K extends NumericKind>*/(kind/*: K*/, n/*: bigint*/, d = 1n)/*: Scalar<K>*/ {
  if (!["rat","real","f32","f64"].includes(kind) || typeof n !== "bigint" || typeof d !== "bigint")
    throw new TypeError("InvalidArguments");
  if (!d) throw new Error("DivisionByZero");
  const sign = (n < 0n) !== (d < 0n) ? -1n : 1n;
  n = magnitude(n); d = magnitude(d);
  if (n && kind !== "rat") {
    const base = kind === "real" ? 10n : 2n;
    const bits = kind === "real" ? NUMBER_PRECISION : kind === "f32" ? 24n : 53n;
    const power = exponentOf(n, d, base);
    let step = power - bits + 1n;
    if (kind !== "real") {
      const min = kind === "f32" ? -149n : -1074n;
      if (step < min) step = min;
    }
    const up = step > 0n ? base ** step : 1n, down = step < 0n ? base ** -step : 1n;
    n = nearest(n * down, d * up) * up;
    d = down;
    if (kind !== "real" && n >= d << (kind === "f32" ? 128n : 1024n)) throw new Error("Overflow");
  }
  let a = n, b = d;
  while (b) [a,b] = [b, a % b];
  const v = Object.freeze({kind, n:sign * (n / a), d:d / a});
  numericValues.add(v);
  return v;
}
function convertNumber/*<K extends NumericKind>*/(k/*: K*/, x/*: Numeric*/)/*: Scalar<K>*/ {
  return typeof x === "bigint" ? makeNumber(k,x) : makeNumber(k,x.n,x.d);
}
function negNumber/*<K extends NumericKind>*/(x/*: Scalar<K>*/) {
  return makeNumber(x.kind, -x.n, x.d);
}
function numberOp/*<K extends NumericKind>*/(k/*: K*/, op/*: string*/, x/*: Numeric*/, y/*: Numeric*/) {
  const a = convertNumber(k,x), b = convertNumber(k,y);
  if (op === "+") return makeNumber(k, a.n*b.d+b.n*a.d, a.d*b.d);
  if (op === "-") return makeNumber(k, a.n*b.d-b.n*a.d, a.d*b.d);
  if (op === "*") return makeNumber(k, a.n*b.n, a.d*b.d);
  if (op === "/") return makeNumber(k, a.n*b.d, a.d*b.n);
  const exp = convertNumber("rat",y);
  if (exp.d !== 1n) throw new Error("DomainError");
  return exp.n < 0n ? makeNumber(k, a.d ** -exp.n, a.n ** -exp.n)
                    : makeNumber(k, a.n ** exp.n, a.d ** exp.n);
}
function numberTest(op/*: string*/, x/*: Numeric*/, y/*: Numeric*/) {
  const a = convertNumber("rat",x), b = convertNumber("rat",y);
  const delta = a.n*b.d - b.n*a.d;
  if (op === "<") return delta < 0n;
  if (op === ">") return delta > 0n;
  if (op === "<=") return delta <= 0n;
  if (op === ">=") return delta >= 0n;
  const kind = (v/*: Numeric*/) => typeof v === "bigint" ? "int" : v.kind;
  return (op[0] === "=") === (delta === 0n && (op.length === 2 || kind(x) === kind(y)));
}
function approxNumber(x/*: Numeric*/, y/*: Numeric*/, tolerance/*: Numeric*/) {
  const diff = numberOp("rat","-",x,y), t = convertNumber("rat",tolerance);
  if (t.n < 0n) throw new Error("DomainError");
  return magnitude(diff.n)*t.d <= t.n*diff.d;
}
function sqrtNumber(x/*: Numeric*/) {
  const {n,d} = convertNumber("rat",x);
  if (n < 0n) throw new Error("DomainError");
  if (!n) return makeNumber("real",0n);
  const power = exponentOf(n,d,10n);
  const scale = NUMBER_PRECISION - 1n - (power < 0n ? (power - 1n)/2n : power/2n);
  const up = scale < 0n ? 10n ** -scale : 1n, down = scale > 0n ? 10n ** scale : 1n;
  const numerator = n*down*down, denominator = d*up*up;
  let r = 10n ** NUMBER_PRECISION;
  for (;;) {
    const next = (r + numerator / (denominator*r)) / 2n;
    if (next >= r) break;
    r = next;
  }
  const delta = 4n*numerator - (2n*r+1n)**2n*denominator;
  if (delta > 0n || (delta === 0n && r%2n)) r++;
  return makeNumber("real",r*up,down);
}
function numberText(v/*: Scalar*/) {
  const {kind,n,d} = v;
  if (kind === "f32" || kind === "f64") {
    const value = Number(n) * 2 ** (1 - d.toString(2).length);
    const abs = Math.abs(value);
    if (abs >= 1e16 || (abs && abs < 1e-4))
      return value.toExponential().replace(/e([+-])(\d)$/, "e$10$2");
    return String(value) + (Number.isInteger(value) ? ".0" : "");
  }
  let rest = d;
  for (const p of [2n,5n]) while (rest % p === 0n) rest /= p;
  if (rest !== 1n) return String(n) + "/" + d;
  const sign = n < 0n ? "-" : "";
  let q = magnitude(n), digits = "";
  if (kind === "real" && q) {
    const power = exponentOf(q,d,10n);
    if (power < -6n || power >= NUMBER_PRECISION) {
      const k = NUMBER_PRECISION - 1n - power;
      const coeff = String(k < 0n ? q / (d * 10n ** -k) : (q * 10n ** k) / d);
      const tail = coeff.slice(1).replace(/0+$/, "");
      return sign + coeff[0] + (tail ? "."+tail : "") + "E" + (power >= 0n ? "+" : "") + power;
    }
  }
  const whole = String(q / d);
  q %= d;
  while (q) { q *= 10n; digits += String(q / d); q %= d; }
  return sign + whole + (digits ? "."+digits : "");
}
'''
