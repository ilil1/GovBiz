"""Fail closed on unreviewed DB changes before publishing rollback-capable releases."""

import ast
import os
import re
import subprocess
from pathlib import Path

FLYWAY = ("core-service", "catalog-service")
OPS = "ops-service"
SERVICES = (*FLYWAY, OPS)
IDENT = r"(?:[a-zA-Z_]\w*|`[a-zA-Z_]\w*`)"
TYPE = (r"(?:(?:tinyint|smallint|int|bigint|integer|boolean|text|longtext|json|date|double|float)"
        r"|(?:char|varchar|binary|varbinary)\(\d+\)|decimal\(\d+,\s*\d+\)"
        r"|(?:datetime|timestamp)(?:\(\d\))?)")
COLUMN = rf"add\s+column\s+{IDENT}\s+{TYPE}\s+null(?:\s+default\s+null)?"
ADD = re.compile(rf"alter\s+table\s+{IDENT}\s+{COLUMN}(?:\s*,\s*{COLUMN})*", re.I | re.ASCII)
CREATE = re.compile(
    rf"create\s+table\s+{IDENT}\s*\([\w\s(),`]+\)"
    r"(?:\s+engine\s*=\s*InnoDB)?(?:\s+default\s+charset\s*=\s*utf8mb4)?", re.I | re.ASCII)


def additive_sql(text):
    # Only whole-line comments. Never discard executable MySQL comments or trailing DDL.
    if "/*" in text or "\r" in text.replace("\r\n", ""):
        return False
    sql = re.sub(r"^[ \t]*--[ \t].*$", "", text, flags=re.M)
    statements = [part.strip() for part in sql.split(";") if part.strip()]
    return bool(statements) and all(
        ADD.fullmatch(part) or (CREATE.fullmatch(part) and not re.search(
            r"\b(references|foreign|select|like|as)\b", part, re.I))
        for part in statements
    )


def keywords(call, module, allowed):
    if (not isinstance(call, ast.Call) or call.args or not isinstance(call.func, ast.Attribute)
            or not isinstance(call.func.value, ast.Name) or call.func.value.id != module
            or call.func.attr not in allowed or any(k.arg is None for k in call.keywords)):
        raise ValueError("Unsupported migration expression")
    return {k.arg: k.value for k in call.keywords}


def simple_field(node, *, new_table):
    field = keywords(node, "models", {
        "CharField", "TextField", "IntegerField", "BigIntegerField", "BooleanField",
        "DateTimeField", "DateField", "FloatField", "DecimalField", "UUIDField", "JSONField",
        "AutoField", "BigAutoField",
    })
    values = {k: ast.literal_eval(v) for k, v in field.items()}
    if new_table:
        return True
    return (node.func.attr not in {"AutoField", "BigAutoField"} and values.get("null") is True
            and set(values) <= {"null", "blank", "max_length", "decimal_places", "max_digits"})


def additive_django(text):
    # Inspect declarations without importing the candidate migration or running its code.
    try:
        tree = ast.parse(text)
        imports, migration = tree.body
        if (not isinstance(imports, ast.ImportFrom) or imports.module != "django.db" or imports.level
                or sorted((a.name, a.asname) for a in imports.names) != [("migrations", None), ("models", None)]
                or not isinstance(migration, ast.ClassDef) or migration.name != "Migration"
                or migration.decorator_list or migration.keywords
                or [ast.unparse(base) for base in migration.bases] != ["migrations.Migration"]):
            return False
        dependencies, operations = migration.body
        for item, name in ((dependencies, "dependencies"), (operations, "operations")):
            if (not isinstance(item, ast.Assign) or len(item.targets) != 1
                    or not isinstance(item.targets[0], ast.Name) or item.targets[0].id != name
                    or not isinstance(item.value, ast.List)):
                return False
        if not ast.literal_eval(dependencies.value) or not operations.value.elts:
            return False
        for item in operations.value.elts:
            args = keywords(item, "migrations", {"AddField", "CreateModel"})
            if item.func.attr == "CreateModel":
                if (set(args) != {"name", "fields"} or not isinstance(ast.literal_eval(args["name"]), str)
                        or not isinstance(args["fields"], ast.List) or not args["fields"].elts):
                    return False
                for pair in args["fields"].elts:
                    if not isinstance(pair, ast.Tuple):
                        return False
                    name, field = pair.elts
                    if not isinstance(ast.literal_eval(name), str) or not simple_field(field, new_table=True):
                        return False
                continue
            if set(args) != {"model_name", "name", "field"}:
                return False
            if not all(isinstance(ast.literal_eval(args[k]), str) for k in ("name", "model_name")):
                return False
            if not simple_field(args["field"], new_table=False):
                return False
        return True
    except (ValueError, SyntaxError, TypeError):
        return False


def migration_path(service, path):
    if service == OPS:
        return path.startswith("backend/ops-service/") and "/migrations/" in path
    return service in FLYWAY and path.startswith(f"backend/{service}/src/main/resources/db/migration/")


def verify(root, service, base, head, paths):
    changed = [path for path in paths if migration_path(service, path)]
    if not changed:
        return

    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], timeout=60)

    pattern = r"(\d+)_\w+\.py" if service == OPS else r"V(\d+)__\w+\.sql"
    history = {}
    for path in sorted(changed):
        directory, filename = path.rsplit("/", 1)
        if directory not in history:
            old = git("ls-tree", "-z", "--name-only", base, "--", directory + "/").decode().split("\0")
            numbers = [int(m[1]) for p in old if (m := re.fullmatch(pattern, Path(p).name))]
            history[directory] = (set(old), max(numbers, default=0), set())
        applied, latest, added = history[directory]
        if path in applied:
            raise ValueError(f"{service}: applied migrations must not be edited, renamed or deleted")
        match = re.fullmatch(pattern, filename)
        if not match or int(match[1]) <= latest or int(match[1]) in added:
            raise ValueError(f"Expected a new, increasing migration version: {path}")
        added.add(int(match[1]))
        if not git("ls-tree", head, "--", path).startswith(b"100644 blob "):
            raise ValueError(f"Expected a regular migration file: {path}")
        text = git("show", head + ":" + path).decode()
        if not (additive_django(text) if service == OPS else additive_sql(text)):
            raise ValueError(f"Cannot establish backward compatibility for {path}. "
                             "Use nullable column additions or a separately reviewed migration.")


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[2]
    base = os.environ.get("SCHEMA_BASE") or "HEAD^"
    if base == "0" * 40:
        base = "HEAD^"
    if base != "HEAD^" and not re.fullmatch("[0-9a-f]{40}", base):
        raise ValueError("Invalid CI base")
    files = subprocess.check_output(["git", "-C", str(root), "diff", "--name-only", "--no-renames",
                                     "-z", base, "HEAD", "--"]).decode().split("\0")
    for service in SERVICES:
        verify(root, service, base, "HEAD", files)
