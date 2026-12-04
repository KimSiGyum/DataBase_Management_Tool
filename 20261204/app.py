"""SQLite 데이터베이스 관리 앱 (파이썬 표준 라이브러리만 사용)

실행:  python app.py [DB파일경로] [--port 8765]
브라우저: http://127.0.0.1:8765
"""
import csv
import io
import json
import os
import re
import sqlite3
import sys
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
LOCK = threading.RLock()
STATE = {"conn": None, "path": None}


def q(name):
    """식별자 따옴표 처리."""
    return '"' + str(name).replace('"', '""') + '"'


def open_db(path):
    path = os.path.abspath(os.path.expanduser(path))
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = None
    conn.create_function("REGEXP", 2, _regexp)   # SQL 에서 값 REGEXP '패턴' 사용 가능
    if STATE["conn"]:
        STATE["conn"].close()
    STATE["conn"], STATE["path"] = conn, path
    return path


def conn():
    if STATE["conn"] is None:
        raise ValueError("열려 있는 데이터베이스가 없습니다.")
    return STATE["conn"]


def jv(v):
    if isinstance(v, (bytes, bytearray, memoryview)):
        return f"<BLOB {len(bytes(v))} bytes>"
    return v


def table_exists(name):
    r = conn().execute(
        "SELECT 1 FROM sqlite_master WHERE name=? AND type IN ('table','view')", (name,)
    ).fetchone()
    if not r:
        raise ValueError(f"테이블을 찾을 수 없습니다: {name}")


def columns(table):
    return [
        {"name": r[1], "type": r[2], "notnull": bool(r[3]), "default": r[4], "pk": r[5]}
        for r in conn().execute(f"PRAGMA table_info({q(table)})")
    ]


def has_rowid(table):
    try:
        conn().execute(f"SELECT rowid FROM {q(table)} LIMIT 0")
        return True
    except sqlite3.Error:
        return False


# ---------------------------------------------------------------- actions
def a_open(d):
    path = d.get("path", "").strip()
    if not path:
        raise ValueError("경로를 입력하세요.")
    return {"path": open_db(path)}


def a_info(d):
    return {"path": STATE["path"]}


def a_tables(d):
    out = []
    for name, typ in conn().execute(
        "SELECT name, type FROM sqlite_master WHERE type IN ('table','view') "
        "AND name NOT LIKE 'sqlite_%' ORDER BY type, name"
    ):
        n = conn().execute(f"SELECT COUNT(*) FROM {q(name)}").fetchone()[0]
        out.append({"name": name, "type": typ, "count": n})
    return {"tables": out}


def a_schema(d):
    t = d["table"]
    table_exists(t)
    kind, sql = conn().execute("SELECT type, sql FROM sqlite_master WHERE name=?", (t,)).fetchone()
    idx = [r[0] for r in conn().execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL", (t,))]
    return {"columns": columns(t), "sql": sql, "indexes": idx, "rowid": has_rowid(t), "kind": kind}


def a_rows(d):
    t = d["table"]
    table_exists(t)
    cols = columns(t)
    page, size = max(int(d.get("page", 1)), 1), min(max(int(d.get("size", 50)), 1), 500)
    search = d.get("search", "").strip()
    clauses, params = [], []
    if search:
        clauses.append("(" + " OR ".join(f"CAST({q(c['name'])} AS TEXT) LIKE ?" for c in cols) + ")")
        params += [f"%{search}%"] * len(cols)
    if d.get("filter"):                       # 검증 탭에서 넘어온 필터 (문제 행만 보기)
        fs, fp = filter_where(t, d["filter"])
        clauses.append(f"({fs})")
        params += fp
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    order = ""
    if d.get("sort") in [c["name"] for c in cols]:
        order = f" ORDER BY {q(d['sort'])} {'DESC' if d.get('desc') else 'ASC'}"
    rid = has_rowid(t)
    sel = "rowid AS __rowid__, *" if rid else "*"
    total = conn().execute(f"SELECT COUNT(*) FROM {q(t)}{where}", params).fetchone()[0]
    cur = conn().execute(
        f"SELECT {sel} FROM {q(t)}{where}{order} LIMIT ? OFFSET ?",
        params + [size, (page - 1) * size],
    )
    rows = [[jv(v) for v in r] for r in cur.fetchall()]
    return {"columns": [c["name"] for c in cols], "rowid": rid, "rows": rows,
            "total": total, "page": page, "size": size,
            "marks": rule_marks(t, rows, [c["name"] for c in cols]) if rid else {}}


def coerce(values):
    """{"col": {"v": 값, "null": bool}} -> {"col": 값}"""
    return {k: (None if x.get("null") else x.get("v")) for k, x in values.items()}


def a_insert(d):
    t = d["table"]
    table_exists(t)
    vals = coerce(d["values"])
    if vals:
        names = list(vals)
        sql = f"INSERT INTO {q(t)} ({', '.join(map(q, names))}) VALUES ({', '.join('?' * len(names))})"
        conn().execute(sql, [vals[n] for n in names])
    else:
        conn().execute(f"INSERT INTO {q(t)} DEFAULT VALUES")
    conn().commit()
    return {"ok": True}


def a_update(d):
    t = d["table"]
    table_exists(t)
    vals = coerce(d["values"])
    names = list(vals)
    sql = f"UPDATE {q(t)} SET {', '.join(q(n) + '=?' for n in names)} WHERE rowid=?"
    conn().execute(sql, [vals[n] for n in names] + [d["rowid"]])
    conn().commit()
    return {"ok": True}


def a_delete(d):
    t = d["table"]
    table_exists(t)
    ids = d["rowids"]
    conn().executemany(f"DELETE FROM {q(t)} WHERE rowid=?", [(i,) for i in ids])
    conn().commit()
    return {"deleted": len(ids)}


def a_drop(d):
    t = d["table"]
    table_exists(t)
    kind = conn().execute("SELECT type FROM sqlite_master WHERE name=?", (t,)).fetchone()[0]
    conn().execute(f"DROP {'VIEW' if kind == 'view' else 'TABLE'} {q(t)}")
    conn().commit()
    set_rules(t, [])
    return {"ok": True}


def a_create(d):
    name = d["name"].strip()
    if not name:
        raise ValueError("테이블 이름을 입력하세요.")
    defs, pks = [], [c for c in d["columns"] if c.get("pk")]
    for c in d["columns"]:
        if not c["name"].strip():
            continue
        s = f"{q(c['name'].strip())} {c.get('type') or 'TEXT'}"
        if c.get("pk") and len(pks) == 1:
            s += " PRIMARY KEY" + (" AUTOINCREMENT" if c.get("ai") and (c.get("type") or "").upper() == "INTEGER" else "")
        if c.get("notnull"):
            s += " NOT NULL"
        defs.append(s)
    if len(pks) > 1:
        defs.append("PRIMARY KEY (" + ", ".join(q(c["name"].strip()) for c in pks) + ")")
    if not defs:
        raise ValueError("컬럼을 하나 이상 입력하세요.")
    conn().execute(f"CREATE TABLE {q(name)} ({', '.join(defs)})")
    conn().commit()
    return {"ok": True}


def split_statements(sql):
    out, buf = [], ""
    for part in re.split(r"(?<=;)", sql):  # ';' 뒤에서 자르고 완결된 문장만 확정
        buf += part
        if sqlite3.complete_statement(buf):
            out.append(buf.strip())
            buf = ""
    if buf.strip():
        out.append(buf.strip())
    return out


def a_sql(d):
    stmts = split_statements(d["sql"])
    if not stmts:
        raise ValueError("SQL을 입력하세요.")
    result, affected = None, 0
    c = conn()
    try:
        for s in stmts:
            cur = c.execute(s)
            if cur.description:
                rows = cur.fetchmany(1000)
                result = {"columns": [x[0] for x in cur.description],
                          "rows": [[jv(v) for v in r] for r in rows],
                          "truncated": cur.fetchone() is not None}
            else:
                affected += max(cur.rowcount, 0)
        c.commit()
    except Exception:
        c.rollback()
        raise
    return result or {"columns": [], "rows": [], "message": f"실행 완료 (영향받은 행: {affected})"}


def a_import(d):
    t = d["table"].strip()
    reader = list(csv.reader(io.StringIO(d["csv"])))
    if len(reader) < 1:
        raise ValueError("CSV가 비어 있습니다.")
    head, body = [h.strip() for h in reader[0]], reader[1:]
    if not all(head):
        raise ValueError("CSV 첫 줄(헤더)에 빈 컬럼 이름이 있습니다.")
    c = conn()
    exists = c.execute("SELECT 1 FROM sqlite_master WHERE name=? AND type='table'", (t,)).fetchone()
    if not exists:
        c.execute(f"CREATE TABLE {q(t)} ({', '.join(q(h) + ' TEXT' for h in head)})")
    c.executemany(
        f"INSERT INTO {q(t)} ({', '.join(map(q, head))}) VALUES ({', '.join('?' * len(head))})",
        [r + [None] * (len(head) - len(r)) for r in body if any(r)],
    )
    c.commit()
    return {"imported": len(body)}


TYPE_RE = re.compile(r"^[A-Za-z0-9_ (),]*$")
CONSTRAINT_RE = re.compile(r"\b(UNIQUE|CHECK|FOREIGN\s+KEY|REFERENCES|COLLATE|GENERATED)\b", re.I)


def _norm(s):
    return (s or "").strip()


def make_backup():
    """현재 DB 파일을 'DB파일명.날짜-시각.bak' 으로 복사(SQLite 백업 API 사용)."""
    conn().commit()
    dst_path = f"{STATE['path']}.{time.strftime('%Y%m%d-%H%M%S')}.bak"
    dst = sqlite3.connect(dst_path)
    try:
        conn().backup(dst)
    finally:
        dst.close()
    return dst_path


def col_def(c, inline_pk=False, ai=False):
    s = f"{q(c['name'])} {c['type']}".strip()
    if inline_pk:
        s += " PRIMARY KEY" + (" AUTOINCREMENT" if ai else "")
    if c["notnull"]:
        s += " NOT NULL"
    if c["default"] is not None:
        s += f" DEFAULT {c['default']}"
    return s


def plan_alter(d):
    t = d["table"]
    row = conn().execute("SELECT type, sql FROM sqlite_master WHERE name=?", (t,)).fetchone()
    if not row or row[0] != "table":
        raise ValueError("뷰이거나 존재하지 않는 테이블은 구조를 수정할 수 없습니다.")
    orig_sql = row[1] or ""
    old = columns(t)
    oldmap = {c["name"]: c for c in old}

    new, seen, seen_orig = [], set(), set()
    for c in d["columns"]:
        name = _norm(c.get("name"))
        if not name:
            raise ValueError("컬럼 이름이 비어 있습니다.")
        if name.lower() in seen:
            raise ValueError(f"컬럼 이름이 중복됩니다: {name}")
        seen.add(name.lower())
        typ = _norm(c.get("type"))
        if not TYPE_RE.match(typ):
            raise ValueError(f"올바르지 않은 타입입니다: {typ}")
        orig = c.get("orig")
        if orig is not None:
            if orig not in oldmap or orig in seen_orig:
                raise ValueError("컬럼 정보가 현재 구조와 다릅니다. 새로고침 후 다시 시도하세요.")
            seen_orig.add(orig)
        new.append({"orig": orig, "name": name, "type": typ, "notnull": bool(c.get("notnull")),
                    "default": _norm(c.get("default")) or None, "pk": bool(c.get("pk"))})
    if not new:
        raise ValueError("컬럼이 하나 이상 있어야 합니다.")
    new_table = _norm(d.get("new_table")) or t
    if new_table.lower() != t.lower() and conn().execute(
            "SELECT 1 FROM sqlite_master WHERE lower(name)=lower(?)", (new_table,)).fetchone():
        raise ValueError(f"이미 같은 이름의 테이블/뷰가 있습니다: {new_table}")

    kept = [c for c in new if c["orig"] is not None]
    added = [c for c in new if c["orig"] is None]
    dropped = [o for o in old if o["name"] not in seen_orig]
    idx_cols = set()
    for r in conn().execute(f"PRAGMA index_list({q(t)})").fetchall():
        for ir in conn().execute(f"PRAGMA index_info({q(r[1])})").fetchall():
            idx_cols.add(ir[2])

    # ALTER TABLE 만으로 가능한지 판단
    simple = True
    seq = [c["orig"] for c in kept]
    if seq != [o["name"] for o in old if o["name"] in seen_orig]:
        simple = False                                   # 컬럼 순서 변경
    flags = [c["orig"] is not None for c in new]
    if flags != sorted(flags, reverse=True):
        simple = False                                   # 새 컬럼이 기존 컬럼보다 앞에 있음
    for c in kept:
        o = oldmap[c["orig"]]
        if (c["type"].upper() != (o["type"] or "").upper() or c["notnull"] != o["notnull"]
                or c["default"] != o["default"] or c["pk"] != bool(o["pk"])):
            simple = False
    for c in added:
        dv = (c["default"] or "").upper()
        if c["pk"] or (c["notnull"] and c["default"] is None) or "CURRENT_" in dv or "(" in dv:
            simple = False
    for o in dropped:
        if o["pk"] or o["name"] in idx_cols:
            simple = False
    origs = {c["orig"] for c in kept}
    if any(c["name"] != c["orig"] and c["name"] in origs for c in kept):
        simple = False                                   # 이름 맞바꾸기 등 충돌 가능

    warnings, steps = [], []
    destructive = bool(dropped)
    if dropped:
        warnings.append("컬럼 삭제: 아래 컬럼의 데이터가 영구히 사라집니다 → " + ", ".join(o["name"] for o in dropped))

    if simple:
        mode = "alter"
        for o in dropped:
            steps.append((f"ALTER TABLE {q(t)} DROP COLUMN {q(o['name'])}", "normal"))
        for c in kept:
            if c["name"] != c["orig"]:
                steps.append((f"ALTER TABLE {q(t)} RENAME COLUMN {q(c['orig'])} TO {q(c['name'])}", "normal"))
        for c in added:
            steps.append((f"ALTER TABLE {q(t)} ADD COLUMN {col_def(c)}", "normal"))
        if new_table != t:
            steps.append((f"ALTER TABLE {q(t)} RENAME TO {q(new_table)}", "normal"))
    else:
        mode = "rebuild"
        tmp = f"__rebuild_{t}"
        pks = [c for c in new if c["pk"]]
        single = len(pks) == 1
        ai = single and "AUTOINCREMENT" in orig_sql.upper() and pks[0]["type"].upper() == "INTEGER"
        defs = [col_def(c, inline_pk=single and c["pk"], ai=ai) for c in new]
        if len(pks) > 1:
            defs.append("PRIMARY KEY (" + ", ".join(q(c["name"]) for c in pks) + ")")
        steps.append((f"CREATE TABLE {q(tmp)} (\n  " + ",\n  ".join(defs) + "\n)", "normal"))
        if kept:
            exprs = []
            for c in kept:
                o = oldmap[c["orig"]]
                if c["notnull"] and not o["notnull"] and c["default"] is not None:
                    exprs.append(f"COALESCE({q(c['orig'])}, {c['default']})")   # NULL 은 기본값으로 채움
                else:
                    exprs.append(q(c["orig"]))
            steps.append((f"INSERT INTO {q(tmp)} ({', '.join(q(c['name']) for c in kept)})\nSELECT {', '.join(exprs)}\nFROM {q(t)}", "normal"))
        steps.append((f"DROP TABLE {q(t)}", "normal"))
        steps.append((f"ALTER TABLE {q(tmp)} RENAME TO {q(t)}", "normal"))
        extra = [r[0] for r in conn().execute(
            "SELECT sql FROM sqlite_master WHERE tbl_name=? AND type IN ('index','trigger') AND sql IS NOT NULL", (t,))]
        for s in extra:
            steps.append((s, "optional"))
        if new_table != t:
            steps.append((f"ALTER TABLE {q(t)} RENAME TO {q(new_table)}", "final"))
        warnings.append("ALTER TABLE 로는 불가능한 변경이라 테이블을 새로 만들어 데이터를 복사합니다. 오류가 나면 전부 롤백됩니다.")
        if CONSTRAINT_RE.search(orig_sql):
            destructive = True
            warnings.append("기존 테이블의 UNIQUE / CHECK / 외래키(FOREIGN KEY) / COLLATE 제약은 이 화면에서 다루지 않아 새 테이블에 유지되지 않습니다.")
        if extra:
            warnings.append("인덱스·트리거는 새 구조에서 유효할 때만 다시 만들어집니다. (이름을 바꾼/삭제한 컬럼을 쓰는 것은 제외)")
        changed_types = [c["name"] for c in kept if c["type"].upper() != (oldmap[c["orig"]]["type"] or "").upper()]
        if changed_types:
            destructive = True
            warnings.append("타입 변경: 값이 새 타입에 맞게 변환될 수 있습니다 → " + ", ".join(changed_types))
    return {"mode": mode, "statements": [s for s, _ in steps], "kinds": [k for _, k in steps],
            "warnings": warnings, "destructive": destructive}


def a_alter(d):
    p = plan_alter(d)
    if d.get("preview"):
        return p
    if not p["statements"]:
        raise ValueError("변경 사항이 없습니다.")
    backup = make_backup() if d.get("backup", True) else None
    c = conn()
    fk = c.execute("PRAGMA foreign_keys").fetchone()[0]
    if fk:
        c.execute("PRAGMA foreign_keys=OFF")   # DROP TABLE 시 연쇄 삭제 방지 (트랜잭션 밖에서만 변경 가능)
    skipped = []
    try:
        c.execute("BEGIN")
        if p["mode"] == "rebuild":
            c.execute("PRAGMA legacy_alter_table=ON")
        for sql, kind in zip(p["statements"], p["kinds"]):
            if kind == "final":
                c.execute("PRAGMA legacy_alter_table=OFF")
            try:
                c.execute(sql)
            except sqlite3.Error as e:
                if kind != "optional":
                    raise
                skipped.append(f"{sql.strip().splitlines()[0][:70]} → {e}")
        c.execute("COMMIT")
    except Exception as e:
        if c.in_transaction:
            c.execute("ROLLBACK")
        raise ValueError(f"{e}\n(롤백되어 데이터는 변경되지 않았습니다.)")
    finally:
        c.execute("PRAGMA legacy_alter_table=OFF")
        if fk:
            c.execute("PRAGMA foreign_keys=ON")
    migrate_rules(d["table"], _norm(d.get("new_table")) or d["table"], d["columns"])
    return {"ok": True, "backup": backup, "skipped": skipped, "mode": p["mode"]}


# ---------------------------------------------------------------- 데이터 검증
RULES_FILE = os.path.join(HERE, "rules.json")     # 검증 규칙 저장 파일 (DB 경로|테이블 별)
RULE_TYPES = ("range", "length", "contains", "allowed", "regex", "notblank")
NUMERIC_DECL = re.compile(r"INT|REAL|FLOA|DOUB|NUM|DEC", re.I)


def _regexp(pattern, value):
    if value is None:
        return None
    try:
        return 1 if re.search(pattern, str(value)) else 0
    except re.error:
        return 0


def _rules_all():
    try:
        with open(RULES_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def get_rules(t):
    return _rules_all().get(f"{STATE['path']}|{t}", [])


def set_rules(t, rules):
    allr, key = _rules_all(), f"{STATE['path']}|{t}"
    if rules:
        allr[key] = rules
    elif key in allr:
        del allr[key]
    else:
        return
    tmp = RULES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(allr, f, ensure_ascii=False, indent=1)
    os.replace(tmp, RULES_FILE)


def migrate_rules(t, new_t, columns_spec):
    """구조 수정으로 테이블/컬럼 이름이 바뀌거나 컬럼이 삭제되면 규칙도 따라가게 함."""
    rules = get_rules(t)
    if not rules:
        return
    cmap = {c["orig"]: _norm(c["name"]) for c in columns_spec if c.get("orig") is not None}
    moved = [{**r, "column": cmap[r["column"]]} for r in rules if r["column"] in cmap]
    set_rules(t, [])
    set_rules(new_t, moved)


def _num(v, label, cast):
    v = "" if v is None else str(v).strip()
    if v == "":
        return None
    try:
        x = cast(v)
    except ValueError:
        raise ValueError(f"{label}은(는) 숫자여야 합니다.")
    return int(x) if isinstance(x, float) and x == int(x) else x


def clean_rule(t, r):
    if r.get("column") not in [c["name"] for c in columns(t)]:
        raise ValueError("컬럼을 선택하세요.")
    typ, p = r.get("type"), r.get("params") or {}
    if typ not in RULE_TYPES:
        raise ValueError("규칙 종류가 올바르지 않습니다.")
    out = {}
    if typ in ("range", "length"):
        cast = float if typ == "range" else int
        lo, hi = _num(p.get("min"), "최솟값", cast), _num(p.get("max"), "최댓값", cast)
        if lo is None and hi is None:
            raise ValueError("최솟값이나 최댓값 중 하나는 입력하세요.")
        if lo is not None and hi is not None and lo > hi:
            raise ValueError("최솟값이 최댓값보다 큽니다.")
        out = {"min": lo, "max": hi}
    elif typ == "contains":
        if not str(p.get("text") or ""):
            raise ValueError("포함할 글자를 입력하세요.")
        out = {"text": str(p["text"])}
    elif typ == "allowed":
        vals = [str(v).strip() for v in (p.get("values") or []) if str(v).strip()]
        if not vals:
            raise ValueError("허용 값을 하나 이상 입력하세요.")
        out = {"values": vals}
    elif typ == "regex":
        pat = str(p.get("pattern") or "")
        if not pat:
            raise ValueError("정규식을 입력하세요.")
        try:
            re.compile(pat)
        except re.error as e:
            raise ValueError(f"정규식이 올바르지 않습니다: {e}")
        out = {"pattern": pat}
    return {"id": r.get("id") or uuid.uuid4().hex[:8], "column": r["column"], "type": typ, "params": out}


def rule_desc(r):
    p, typ = r["params"], r["type"]
    if typ in ("range", "length"):
        unit = "" if typ == "range" else "글자 수 "
        lo, hi = p.get("min"), p.get("max")
        if lo is not None and hi is not None:
            return f"{unit}{lo} ~ {hi}"
        return f"{unit}{lo} 이상" if lo is not None else f"{unit}{hi} 이하"
    if typ == "contains":
        return f"'{p['text']}' 포함"
    if typ == "allowed":
        return "허용 값: " + ", ".join(p["values"])
    if typ == "regex":
        return f"형식(정규식): {p['pattern']}"
    return "비어 있지 않음"


def rule_where(r):
    """규칙을 '위반하는' 행의 WHERE 조건과 파라미터."""
    n, p, typ = q(r["column"]), r["params"], r["type"]
    if typ in ("range", "length"):
        expr = n if typ == "range" else f"LENGTH(CAST({n} AS TEXT))"
        conds, prm = [], []
        if p.get("min") is not None:
            conds.append(f"{expr} < ?"); prm.append(p["min"])
        if p.get("max") is not None:
            conds.append(f"{expr} > ?"); prm.append(p["max"])
        pre = f"typeof({n}) NOT IN ('integer','real') OR " if typ == "range" else ""
        return f"{n} IS NOT NULL AND ({pre}{' OR '.join(conds)})", prm
    if typ == "contains":
        return f"{n} IS NOT NULL AND instr(CAST({n} AS TEXT), ?) = 0", [p["text"]]
    if typ == "allowed":
        return (f"{n} IS NOT NULL AND CAST({n} AS TEXT) NOT IN ({','.join('?' * len(p['values']))})",
                list(p["values"]))
    if typ == "regex":
        return f"{n} IS NOT NULL AND NOT (CAST({n} AS TEXT) REGEXP ?)", [p["pattern"]]
    return f"{n} IS NULL OR TRIM(CAST({n} AS TEXT)) = ''", []


def filter_where(t, f):
    """검증 탭 → 데이터 탭 '문제 행만 보기' 필터를 안전한 WHERE 로 변환."""
    kind = f.get("type")
    if kind == "rule":
        for r in get_rules(t):
            if r["id"] == f.get("rule_id"):
                return rule_where(r)
        raise ValueError("규칙을 찾을 수 없습니다.")
    col = f.get("column")
    if col not in [c["name"] for c in columns(t)]:
        raise ValueError("컬럼을 찾을 수 없습니다.")
    n = q(col)
    if kind == "null":
        return f"{n} IS NULL", []
    if kind == "empty":
        return f"typeof({n})='text' AND TRIM({n})=''", []
    if kind == "type" and f.get("typ") in ("integer", "real", "text", "blob"):
        return f"typeof({n}) = ?", [f["typ"]]
    if kind == "eq":
        return f"typeof({n}) IN ('integer','real') AND {n} = ?", [f.get("value")]
    raise ValueError("알 수 없는 필터입니다.")


def rule_marks(t, rows, colnames):
    """현재 페이지 행 중 규칙을 어기는 셀 → {rowid: {컬럼: [이유...]}}"""
    marks, ids = {}, [r[0] for r in rows]
    if not ids:
        return marks
    ph = ",".join("?" * len(ids))
    for r in get_rules(t):
        if r["column"] not in colnames:
            continue
        ws, wp = rule_where(r)
        for (rid,) in conn().execute(f"SELECT rowid FROM {q(t)} WHERE rowid IN ({ph}) AND ({ws})", ids + wp):
            marks.setdefault(str(rid), {}).setdefault(r["column"], []).append(rule_desc(r) + " 위반")
    return marks


def a_check(d):
    t = d["table"]
    row = conn().execute("SELECT type FROM sqlite_master WHERE name=?", (t,)).fetchone()
    if not row or row[0] != "table":
        raise ValueError("뷰이거나 존재하지 않는 테이블은 점검할 수 없습니다.")
    cols = columns(t)
    c = conn()
    total = c.execute(f"SELECT COUNT(*) FROM {q(t)}").fetchone()[0]
    integ = [r[0] for r in c.execute("PRAGMA integrity_check")]
    fk = c.execute(f"PRAGMA foreign_key_check({q(t)})").fetchall()
    stats, issues = [], []
    if integ != ["ok"]:
        issues.append({"level": "error", "text": "DB 파일 무결성 오류: " + " / ".join(integ[:3])})
    if fk:
        issues.append({"level": "error", "text": f"외래키 위반 {len(fk)}건 (존재하지 않는 값을 참조)"})
    pks = [x["name"] for x in sorted((x for x in cols if x["pk"]), key=lambda x: x["pk"])]
    if pks:
        g = ", ".join(q(n) for n in pks)
        dup = c.execute(f"SELECT COUNT(*) FROM (SELECT 1 FROM {q(t)} GROUP BY {g} HAVING COUNT(*) > 1)").fetchone()[0]
        if dup:
            issues.append({"level": "error", "text": f"기본키 중복 {dup}건"})
    for col in cols:
        n = q(col["name"])
        num = f"CASE WHEN typeof({n}) IN ('integer','real') THEN {n} END"
        s = [v or 0 if i != 7 and i != 8 else v for i, v in enumerate(c.execute(
            f"SELECT SUM({n} IS NULL), SUM(typeof({n})='text' AND TRIM({n})=''), COUNT(DISTINCT {n}), "
            f"SUM(typeof({n})='integer'), SUM(typeof({n})='real'), SUM(typeof({n})='text'), "
            f"SUM(typeof({n})='blob'), MIN({num}), MAX({num}) FROM {q(t)}").fetchone())]
        types = {k: v for k, v in zip(("integer", "real", "text", "blob"), s[3:7]) if v}
        stats.append({"name": col["name"], "type": col["type"], "pk": bool(col["pk"]), "nulls": s[0],
                      "empties": s[1], "distinct": s[2], "types": types, "min": s[7], "max": s[8]})
        nm = col["name"]
        if len(types) > 1:
            minority = min(types, key=types.get)
            issues.append({"level": "warn", "text": f"'{nm}' 컬럼에 값의 타입이 섞여 있습니다 ("
                           + ", ".join(f"{k} {v}" for k, v in types.items()) + ")",
                           "filter": {"type": "type", "column": nm, "typ": minority},
                           "label": f"{nm} 컬럼의 {minority} 타입 값"})
        elif types.get("text") and NUMERIC_DECL.search(col["type"] or ""):
            issues.append({"level": "warn", "text": f"숫자 컬럼 '{nm}' 에 문자 값이 {types['text']}건 있습니다",
                           "filter": {"type": "type", "column": nm, "typ": "text"},
                           "label": f"{nm} 컬럼의 문자 값"})
        if s[1]:
            issues.append({"level": "warn", "text": f"'{nm}' 컬럼에 빈 문자열 {s[1]}건",
                           "filter": {"type": "empty", "column": nm}, "label": f"{nm} 컬럼이 빈 문자열"})
        if s[0]:
            pct = round(s[0] * 100 / total, 1) if total else 0
            issues.append({"level": "info", "text": f"'{nm}' 컬럼에 NULL(값 없음) {s[0]}건 ({pct}%)",
                           "filter": {"type": "null", "column": nm}, "label": f"{nm} 컬럼이 NULL"})
    names = [x["name"] for x in cols]
    rules = []
    for r in get_rules(t):
        viol = None
        if r["column"] in names:
            ws, wp = rule_where(r)
            viol = c.execute(f"SELECT COUNT(*) FROM {q(t)} WHERE ({ws})", wp).fetchone()[0]
        rules.append({**r, "desc": rule_desc(r), "violations": viol})
        if viol:
            issues.append({"level": "error", "text": f"규칙 위반: '{r['column']}' {rule_desc(r)} — {viol}건",
                           "filter": {"type": "rule", "rule_id": r["id"]},
                           "label": f"{r['column']} 규칙 위반 ({rule_desc(r)})"})
    order = {"error": 0, "warn": 1, "info": 2}
    issues.sort(key=lambda i: order[i["level"]])
    return {"total": total, "integrity": integ, "columns": stats, "issues": issues, "rules": rules}


def a_rule_save(d):
    t = d["table"]
    table_exists(t)
    rule = clean_rule(t, d["rule"])
    rules = [r for r in get_rules(t) if r["id"] != rule["id"]] + [rule]
    set_rules(t, rules)
    return {"ok": True, "rule": rule}


def a_rule_delete(d):
    t = d["table"]
    set_rules(t, [r for r in get_rules(t) if r["id"] != d["id"]])
    return {"ok": True}


ACTIONS = {k[2:]: v for k, v in globals().items() if k.startswith("a_")}


# ---------------------------------------------------------------- server
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _host_ok(self):
        # DNS 리바인딩 방지: 로컬 호스트 이름만 허용
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, "forbidden", "text/plain")
        u = urlparse(self.path)
        if u.path == "/":
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if u.path == "/export":
            t = parse_qs(u.query).get("table", [""])[0]
            try:
                with LOCK:
                    table_exists(t)
                    cur = conn().execute(f"SELECT * FROM {q(t)}")
                    buf = io.StringIO()
                    w = csv.writer(buf)
                    w.writerow([x[0] for x in cur.description])
                    for r in cur:
                        w.writerow([jv(v) for v in r])
                data = "﻿" + buf.getvalue()  # 엑셀 한글 깨짐 방지(BOM)
                return self._send(200, data, "text/csv; charset=utf-8",
                                  {"Content-Disposition": f'attachment; filename="{re.sub(r"[^\w.-]", "_", t)}.csv"'})
            except Exception as e:
                return self._send(400, str(e), "text/plain; charset=utf-8")
        self._send(404, "not found", "text/plain")

    def do_POST(self):
        if not self._host_ok() or self.headers.get("X-Requested-With") != "dbadmin":
            return self._send(403, json.dumps({"error": "forbidden"}))
        name = urlparse(self.path).path.removeprefix("/api/")
        fn = ACTIONS.get(name)
        if not fn:
            return self._send(404, json.dumps({"error": "unknown action"}))
        try:
            n = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(n) or b"{}")
            with LOCK:
                res = fn(data)
            self._send(200, json.dumps(res, ensure_ascii=False))
        except Exception as e:
            self._send(400, json.dumps({"error": f"{type(e).__name__}: {e}"}, ensure_ascii=False))


def main():
    args = sys.argv[1:]
    port = 8765
    if "--port" in args:
        i = args.index("--port")
        port = int(args[i + 1])
        del args[i:i + 2]
    no_browser = "--no-browser" in args
    args = [a for a in args if a != "--no-browser"]
    open_db(args[0] if args else os.path.join(HERE, "sample.db"))
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}"
    print(f"DB 관리 앱 실행 중: {url}  (종료: Ctrl+C)\n열린 DB: {STATE['path']}")
    if not no_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
