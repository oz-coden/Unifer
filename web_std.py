"""Checked Web bindings for standard values, exact arrays and explicit host services."""
from ir_c import require
import standard_values as std

VALUES = (*std.CONSTRUCTORS, "Random")
TASKS = ("Task<String>", "Running<String>")
GLOBALS = ("fetchText", "readText", "writeText", "assert", "assertEqual", "toRatOrNone", "average")
SIGNATURES = {
    **{"new" + key: (params, key) for key, params in std.CONSTRUCTORS.items()},
    **{kind + "." + name: ((kind, *params), result)
       for kind, methods in std.METHODS.items() for name, (params, result) in methods.items()},
    "newRandom": (("int",), "Random"),
    "Random.nextInt": (("Random", "int", "int"), "(int, Random)"),
    "fetchText": (("String",), "Task<String>"),
    "spawn": (("Task<String>",), "Running<String>"),
    "readText": (("String",), "Result<String, String>"),
    "writeText": (("String", "String"), "Result<int, String>"),
    "assert": (("bool",), "void"),
    "matches": (("String", "String"), "bool"),
    "findAll": (("String", "String"), "Array<String>"),
    "replaceRegex": (("String", "String", "String"), "String"),
    "toRatOrNone": (("String",), "Option<rat>"),
    "ratArray": (("Array<int>",), "Array<rat>"),
    "ratRows": (("Array<Array<int>>",), "Array<Array<rat>>"),
}
OPS = (*SIGNATURES, "Random.choice", "Random.shuffle", "assertEqual", "await", "average", "array.average")


def check(op, types):
    if op in SIGNATURES:
        args, out = SIGNATURES[op]
        require(tuple(types) == args, op + " arguments")
        return out
    if op == "assertEqual":
        require(len(types) == 2 and types[0] == types[1], "assertEqual operands")
        return "void"
    if op == "await":
        require(len(types) == 1 and types[0] in TASKS, "task argument")
        return "String"
    if op in ("average", "array.average"):
        require(len(types) == 1 and types[0] in ("Array<int>", "Array<rat>"), "average arguments")
        return "Option<rat>"
    require(len(types) == 2 and types[0] == "Random" and types[1] in
            ("Array<int>", "Array<String>", "Array<bool>", "Array<rat>"), "random arguments")
    out = types[1] if op == "Random.shuffle" else "Option" + types[1][5:]
    return f"({out}, Random)"


def expression(op, args, raw):
    a, *rest = (f"r{x}" for x in args)
    values = ", ".join([a, *rest])
    if op in ("round", "floor", "ceil") and raw[args[0]] != "int":
        return f'integral({a}, "{op}")'
    if raw[args[0]] == "Array<rat>":
        if op in ("array.sum", "array.product"):
            return f'reduceRat({a}, {str(op == "array.product").lower()})'
        if op in ("array.sorted", "array.sortedDescending"):
            return f'sortRat({a}, {1 if op == "array.sorted" else -1})'
    if op not in OPS:
        return None
    if op in ("readText", "writeText", "fetchText"):
        return f"{op}(host, {values})"
    if op == "await":
        return f"await observe({a})"
    if op in std.REGEX:
        return f'{op}({values})'
    if op.startswith("Random."):
        return f'random{op[7].upper()}{op[8:]}({values})'
    if op == "assertEqual":
        return f"ensure(same({values}))"
    if op == "assert":
        return f"ensure({a})"
    if op.startswith("array."):
        op = op[6:]
    return f"{op.replace('.', '_')}({values})"


HELPERS = r'''
function integral(x/*: Scalar*/, op/*: string*/) {
  const q = x.n / x.d, r = x.n % x.d;
  if (op === "floor") return q - (r < 0n ? 1n : 0n);
  if (op === "ceil") return q + (r > 0n ? 1n : 0n);
  const half = 2n * magnitude(r) - x.d;
  return half < 0n || (half === 0n && q % 2n === 0n) ? q : q + (r < 0n ? -1n : 1n);
}
function toRatOrNone(s/*: string*/) {
  const m = /^([+-]?)([0-9]+)(?:([./])([0-9]+))?$/.exec(s.trim());
  if (!m) return none();
  const n = BigInt(m[2] + (m[3] === "." ? m[4] : ""));
  const d = m[3] === "." ? 10n ** BigInt(m[4].length) : BigInt(m[4] || "1");
  return d ? some(makeNumber("rat", m[1] === "-" ? -n : n, d)) : none();
}
function ratArray(xs/*: readonly bigint[]*/) { return xs.map(x => makeNumber("rat",x)); }
function ratRows(xs/*: readonly (readonly bigint[])[]*/) { return xs.map(ratArray); }
function reduceRat(xs/*: readonly Numeric[]*/, product = false) {
  return xs.reduce/*<rat>*/((acc,x) => numberOp("rat",product ? "*" : "+",acc,x),
                              makeNumber("rat",product ? 1n : 0n));
}
function average(xs/*: readonly Numeric[]*/) {
  return xs.length ? some(numberOp("rat","/",reduceRat(xs),BigInt(xs.length))) : none();
}
function sortRat(xs/*: readonly rat[]*/, order/*: number*/) {
  return xs.slice().sort((a,b) => numberTest("<",a,b) ? -order : numberTest(">",a,b) ? order : 0);
}
function ensure(ok/*: boolean*/) { if (!ok) throw new Error("AssertionError"); }
function pattern(s/*: string*/, whole = false) {
  try { return new RegExp(whole ? "^(?:" + s + ")$" : s, whole ? "u" : "gu"); }
  catch { throw new Error("FormatError"); }
}
function matches(s/*: string*/, re/*: string*/) { return pattern(re,true).test(s); }
function findAll(s/*: string*/, re/*: string*/) { return Array.from(s.matchAll(pattern(re)),m => m[0]); }
function replaceRegex(s/*: string*/, re/*: string*/, text/*: string*/) {
  return s.replace(pattern(re),() => text);
}

/*type UValue<K extends string,T> = Readonly<{tag:K,value:T}>;*/
/*type URandom = UValue<"Random",bigint>;*/
/*type UDate = UValue<"Date",number>;*/
/*type UTime = UValue<"Time",number>;*/
/*type UDateTime = UValue<"DateTime",number>;*/
/*type UDuration = UValue<"Duration",bigint>;*/
/*type UPath = UValue<"Path",string>;*/
const stdValues = new WeakSet/*<object>*/();
function stdValue/*<K extends string,T>*/(tag/*: K*/,value/*: T*/) {
  const v = Object.freeze({tag,value});
  stdValues.add(v);
  return v;
}
function isStd(v/*: unknown*/)/*: v is UDate | UTime | UDateTime | UDuration | UPath | URandom*/ {
  return v !== null && typeof v === "object" && stdValues.has(v);
}
function domain(ok/*: boolean*/) { if (!ok) throw new Error("DomainError"); }
function newRandom(seed/*: bigint*/) { return stdValue("Random",BigInt.asUintN(64,seed)); }
function randomNextInt(rng/*: URandom*/, low/*: bigint*/, high/*: bigint*/) {
  domain(high >= low);
  if (high === low) return tuple(low,rng);
  const bits = (high-low).toString(2).length;
  for (;;) {
    let x = 0n;
    for (let i = 0; i < bits; i += 64) {
      rng = newRandom(rng.value + 0x9e3779b97f4a7c15n);
      let w = rng.value;
      w = BigInt.asUintN(64,(w ^ (w >> 30n)) * 0xbf58476d1ce4e5b9n);
      w = BigInt.asUintN(64,(w ^ (w >> 27n)) * 0x94d049bb133111ebn);
      x |= (w ^ (w >> 31n)) << BigInt(i);
    }
    x = BigInt.asUintN(bits,x);
    if (x <= high-low) return tuple(low+x,rng);
  }
}
function randomChoice/*<T>*/(rng/*: URandom*/,xs/*: readonly T[]*/) {
  if (!xs.length) return tuple(none(),rng);
  const [i,next] = randomNextInt(rng,0n,BigInt(xs.length-1));
  return tuple(some(xs[Number(i)]),next);
}
function randomShuffle/*<T>*/(rng/*: URandom*/,xs/*: readonly T[]*/) {
  const out = xs.slice();
  for (let i = out.length-1; i > 0; --i) {
    const [k,next] = randomNextInt(rng,0n,BigInt(i)), j = Number(k);
    [out[i],out[j]] = [out[j],out[i]];
    rng = next;
  }
  return tuple(out,rng);
}
const dayMs = 86400000;
function calendar/*<K extends "Date" | "DateTime">*/(tag/*: K*/,t/*: number*/) {
  domain(t >= -62135596800000 && t < 253402300800000);
  return stdValue(tag,t);
}
function newDate(y/*: bigint*/,m/*: bigint*/,d/*: bigint*/) {
  domain(y >= 1n && y <= 9999n && m >= 1n && m <= 12n && d >= 1n && d <= 31n);
  const date = new Date(0);
  date.setUTCFullYear(Number(y),Number(m)-1,Number(d));
  domain(date.getUTCDate() === Number(d));
  return calendar("Date",date.getTime());
}
function newTime(h/*: bigint*/,m/*: bigint*/,s/*: bigint*/) {
  domain(h >= 0n && h < 24n && m >= 0n && m < 60n && s >= 0n && s < 60n);
  return stdValue("Time",Number((h*3600n + m*60n + s)*1000n));
}
function newDuration(s/*: bigint*/) {
  domain(s >= -999999999n*86400n && s < 1000000000n*86400n);
  return stdValue("Duration",s);
}
function newDateTime(d/*: UDate*/,t/*: UTime*/) { return calendar("DateTime",d.value+t.value); }
function Date_year(v/*: UDate*/) { return BigInt(new Date(v.value).getUTCFullYear()); }
function Date_month(v/*: UDate*/) { return BigInt(new Date(v.value).getUTCMonth()+1); }
function Date_day(v/*: UDate*/) { return BigInt(new Date(v.value).getUTCDate()); }
function Date_plusDays(v/*: UDate*/,n/*: bigint*/) { return calendar("Date",v.value+Number(n)*dayMs); }
function Date_daysUntil(a/*: UDate*/,b/*: UDate*/) { return BigInt((b.value-a.value)/dayMs); }
function Time_hour(v/*: UTime*/) { return BigInt(new Date(v.value).getUTCHours()); }
function Time_minute(v/*: UTime*/) { return BigInt(new Date(v.value).getUTCMinutes()); }
function Time_second(v/*: UTime*/) { return BigInt(new Date(v.value).getUTCSeconds()); }
function Duration_seconds(v/*: UDuration*/) { return v.value; }
function Duration_plus(v/*: UDuration*/,by/*: UDuration*/) { return newDuration(v.value+by.value); }
function DateTime_plus(v/*: UDateTime*/,by/*: UDuration*/) { return calendar("DateTime",v.value+Number(by.value)*1000); }
function DateTime_until(a/*: UDateTime*/,b/*: UDateTime*/) { return newDuration(BigInt((b.value-a.value)/1000)); }
function DateTime_date(v/*: UDateTime*/) { return calendar("Date",Math.floor(v.value/dayMs)*dayMs); }
function DateTime_time(v/*: UDateTime*/) { return stdValue("Time",v.value-DateTime_date(v).value); }
function newPath(s/*: string*/) {
  const prefix = /^\/\/(?!\/)/.test(s) ? "//" : s.startsWith("/") ? "/" : "";
  return stdValue("Path",(prefix + s.split("/").filter(x => x && x !== ".").join("/")) || ".");
}
function Path_join(p/*: UPath*/,s/*: string*/) {
  return newPath(s.startsWith("/") ? s : p.value + (p.value.endsWith("/") ? "" : "/") + s);
}
function Path_name(p/*: UPath*/) { return p.value === "." ? "" : p.value.split("/").pop() || ""; }
function Path_parent(p/*: UPath*/) { return newPath(p.value.slice(0,p.value.length-Path_name(p).length)); }
function Path_extension(p/*: UPath*/) {
  const n = Path_name(p), i = n.lastIndexOf(".");
  return i > 0 && i < n.length-1 ? n.slice(i) : "";
}
function stdText(v/*: UDate | UTime | UDateTime | UDuration | UPath | URandom*/) {
  if (v.tag === "Path") return v.value;
  if (v.tag === "Random") return "Generator(state=" + v.value + ")";
  if (v.tag === "Duration") {
    const d = Math.floor(Number(v.value)/86400), t = Number(v.value)-d*86400;
    return (d ? d + (Math.abs(d) === 1 ? " day, " : " days, ") : "") +
      Math.floor(t/3600) + new Date(t*1000).toISOString().slice(13,19);
  }
  const s = new Date(v.value).toISOString();
  if (v.tag === "Date") return s.slice(0,10);
  if (v.tag === "Time") return s.slice(11,19);
  return s.slice(0,19).replace("T"," ") + "+00:00";
}

/*type WebHost = {*/
/*  readText?: (path:string) => string,*/
/*  writeText?: (path:string, text:string) => void,*/
/*  fetchText?: (url:string) => string | Promise<string>*/
/*};*/
function readText(host/*: WebHost*/, path/*: string*/)/*: Result<string,string>*/ {
  if (!host.readText) return err("PermissionDenied");
  try {
    const s = host.readText(path);
    if (typeof s !== "string") return err("IOError");
    if (new TextEncoder().encode(s).length > 4194304) return err("TooLarge");
    return ok(s.replace(/^\uFEFF/,""));
  } catch { return err("IOError"); }
}
function writeText(host/*: WebHost*/, path/*: string*/, text/*: string*/)/*: Result<bigint,string>*/ {
  if (!host.writeText) return err("PermissionDenied");
  const n = new TextEncoder().encode(text).length;
  if (n > 4194304) return err("TooLarge");
  try { host.writeText(path,text); return ok(BigInt(n)); }
  catch { return err("IOError"); }
}
/*type UTask = Readonly<{start: () => Promise<string>}>;*/
/*type URunning = UTask;*/
const tasks = new WeakMap/*<object,Promise<string> | null>*/();
function fetchText(host/*: WebHost*/, url/*: string*/)/*: UTask*/ {
  async function read() {
    if (!host.fetchText) throw new Error("PermissionDenied");
    try {
      const s = await host.fetchText(url);
      if (typeof s !== "string") throw new TypeError();
      return s;
    } catch { throw new Error("NetworkError"); }
  }
  const task = Object.freeze({start: read});
  tasks.set(task,null);
  return task;
}
function spawn(task/*: UTask*/) {
  if (!tasks.get(task)) {
    const promise = task.start();
    tasks.set(task,promise);
    promise.catch(() => {});
  }
  return task;
}
function observe(task/*: UTask*/) { return tasks.get(spawn(task))/* !*/; }
'''
