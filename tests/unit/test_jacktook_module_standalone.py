"""Provider addons (e.g. script.jacktook.radar) import `jacktook.provider_base`
through Jacktook's `xbmc.python.module` (library="lib"), so `jacktook` is a
top-level package there. Everything provider_base pulls in must stay inside it.
"""
import ast
import os

LIB_JACKTOOK = os.path.join(os.path.dirname(__file__), "..", "..", "lib", "jacktook")


def _imports(module):
    with open(os.path.join(LIB_JACKTOOK, module + ".py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    return [n for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))]


def test_provider_base_import_chain_stays_inside_jacktook_package():
    seen, todo, offenders = set(), ["provider_base"], []
    while todo:
        module = todo.pop()
        if module in seen:
            continue
        seen.add(module)
        for node in _imports(module):
            if isinstance(node, ast.ImportFrom) and node.level >= 2:
                offenders.append("%s: from %s%s" % (module, "." * node.level, node.module or ""))
            elif isinstance(node, ast.ImportFrom) and node.level == 1 and node.module:
                todo.append(node.module.split(".")[0])
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            offenders += ["%s: import %s" % (module, n) for n in names if n == "lib" or n.startswith("lib.")]
    assert offenders == []
