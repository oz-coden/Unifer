"""Bind qualified Unifer names on syntax nodes, retaining original source offsets."""
from grammar.parser import Node
from objects import Unsupported, access


def slot(item):
    if item.kind == 'constant':
        return item.parts.index('=') - 1
    if item.kind == 'alias' and item.parts[0] == 'distinct':
        return 2
    return 1


def bind(project, root, vm):
    project.symbols = {}
    project.resolved = {}
    project.declared = {}
    for decl in root.parts:
        item = decl.parts[-1]
        vm.offset = item.offset
        path = project.origin(item.offset)[0]
        ns = project.namespaces[path]
        if item.kind == "operatorDecl":
            if ns:
                raise Unsupported("use a class operator inside a namespace")
            full = "operator " + item.parts[2]
            if full in project.symbols and project.symbols[full][0] != path:
                raise Unsupported(f"conflicting module declaration: {full}")
            project.symbols[full] = path, access(decl)
            continue
        for target in [item] + item.all("variant"):
            i = 0 if target.kind == "variant" else slot(target)
            short = target.parts[i]
            if short == "main" and (ns or path != project.entry):
                raise Unsupported("only the unqualified entry file can declare main")
            full = ns + "::" + short if ns else short
            pair = path, access(decl)
            if full in project.symbols and project.symbols[full] != pair:
                raise Unsupported(f"conflicting module declaration: {full}")
            project.symbols[full] = pair
            project.declared[id(target)] = full
            target.parts[i] = full

    def resolve(word, node, hidden):
        if not isinstance(word, str):
            return word
        vm.offset = node.offset
        if "::" in word:
            prefix, leaf = word.rsplit("::", 1)
            prefix = project.aliases[path].get(prefix, prefix)
            if prefix != ns and prefix not in project.imports[path]:
                raise Unsupported(f"namespace {prefix} is not imported")
            full = prefix + "::" + leaf
            if full not in project.symbols:
                raise Unsupported(f"unknown declaration {full}")
            project.require(full, node.offset)
        elif word in hidden:
            return word
        else:
            candidate = ns + "::" + word
            full = candidate if ns and candidate in project.symbols else word
        if full in project.symbols:
            project.resolved[node.offset] = full
        return full

    def walk(n, local, params, parent=None):
        k, p = n.kind, n.parts
        if t := n.get("typeParams"):
            params = params.union(t.parts[1:-1:2])
        if k == "namedType":
            p[0] = resolve(p[0], n, params)
            project.require(p[0], n.offset)
        elif k == "permits":
            for i in range(1, len(p), 2):
                p[i] = resolve(p[i], n, params)
                project.require(p[i], n.offset)
        elif k == "constructor":
            p[0] = resolve(p[0], n, ())
        elif k in ("nameUse", "genericCall"):
            if parent == "postfix":
                if isinstance(p[0], str) and "::" in p[0]:
                    raise Unsupported("qualified member after dot")
            else:
                p[0] = resolve(p[0], n, local)
        elif k == "pattern":
            if parent != "pattern" or len(p) > 1 or "::" in p[0]:
                p[0] = resolve(p[0], n, ())
                project.require(p[0], n.offset)
        elif k == "classDecl":
            keys = set()
            if primary := n.get("primary"):
                keys.update(f.get("parameter").parts[1] for f in primary.all("fieldParam"))
            for m in n.all("member"):
                child = m.parts[-1]
                if isinstance(child, Node) and child.kind in ("field", "function", "prototype", "constant"):
                    keys.add(child.parts[slot(child)])
            local = local.union(keys)
        if k in ("function", "constructor", "prototype", "operatorDecl"):
            local = local.union(a.parts[1] for a in n.get("parameters").all("parameter"))
        elif k == "lambda":
            local = local.union([p[0]] if p[0] != "(" else [a.parts[-1] for a in n.all("lambdaArg")])
        elif k == "block":
            local = set(local)
            for stmt in n.all("statement"):
                if f := stmt.get("function"):
                    local.add(f.parts[1])
                walk(stmt, local, params, k)
                if b := stmt.get("binding") or stmt.get("constant"):
                    if unpack := b.get("unpack"):
                        local.update(x.parts[0] for x in unpack.all("slot"))
                    else:
                        local.add(b.parts[slot(b)])
            return
        for c in p:
            if not isinstance(c, Node):
                continue
            scope = local
            if k == "foreachStmt" and c.kind == "block":
                scope = local.union([p[3]])
            if k == "arm" and c.kind != "pattern":
                scope = local.union(x.parts[0] for x in n.get("pattern").all("pattern"))
            walk(c, scope, params, k)

    for decl in root.parts:
        item = decl.parts[-1]
        path = project.origin(item.offset)[0]
        ns = project.namespaces[path]
        walk(item, frozenset(), frozenset())
