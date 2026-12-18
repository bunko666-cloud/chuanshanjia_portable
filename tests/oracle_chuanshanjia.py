#!/usr/bin/env python3
"""
3-way differential oracle for chuanshanjia 0.1.0 vs chuanshanjia_portable 0.1.0.
Compares:
  1) Independent Python reference implementation
  2) Rust chuanshanjia 0.1.0 (when --rust-schema != none)
  3) Pure SQL/PL/pgSQL chuanshanjia_portable 0.1.0

Covers all 19 public functions across normal cases, edge cases, NULLs, nested paths,
non-finite numbers, special keys, CJK strings, and error handling.
"""
import argparse
import json
import math
import os
import subprocess
import sys
from collections import defaultdict


# =========================================================================
# Independent Python reference implementation of chuanshanjia 0.1.0
# =========================================================================

def _find_path(obj, key_path):
    if not isinstance(obj, dict):
        return None, False
    if "." not in key_path:
        if key_path in obj:
            return obj[key_path], True
        return None, False
    cur = obj
    parts = key_path.split(".")
    for i, part in enumerate(parts):
        if not isinstance(cur, dict) or part not in cur:
            return None, False
        cur = cur[part]
        if i == len(parts) - 1:
            return cur, True
    return None, False


def _to_f64(val):
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    try:
        x = float(val)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(x):
        return None
    return x


def _to_group_str(val):
    if isinstance(val, str):
        return val
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        x = _to_f64(val)
        if x is None:
            return None
        if x == math.trunc(x) and abs(x) < 1e15:
            return str(int(x))
        return repr(x)
    return None


def _extract_f64(doc, key):
    if doc is None or key is None:
        return None
    if not isinstance(doc, list):
        return None
    out = []
    for elem in doc:
        if isinstance(elem, dict):
            v, ok = _find_path(elem, key)
            if ok:
                x = _to_f64(v)
                if x is not None:
                    out.append(x)
    return out


def py_csj_array_count(doc, key):
    vals = _extract_f64(doc, key)
    return None if vals is None else len(vals)


def py_csj_array_sum(doc, key):
    vals = _extract_f64(doc, key)
    if not vals:
        return None
    return sum(vals)


def py_csj_array_avg(doc, key):
    vals = _extract_f64(doc, key)
    if not vals:
        return None
    return sum(vals) / len(vals)


def py_csj_array_min(doc, key):
    vals = _extract_f64(doc, key)
    if not vals:
        return None
    return min(vals)


def py_csj_array_max(doc, key):
    vals = _extract_f64(doc, key)
    if not vals:
        return None
    return max(vals)


def py_csj_array_extract_f64(doc, key):
    return _extract_f64(doc, key)


def py_csj_array_stats(doc, key):
    vals = _extract_f64(doc, key)
    if not vals:
        return []
    n = len(vals)
    s = sum(vals)
    mean = s / n
    if n >= 2:
        var = sum((x - mean) ** 2 for x in vals) / (n - 1)
        sd = math.sqrt(var)
    else:
        sd = None
    sv = sorted(vals)
    mid = n // 2
    med = sv[mid] if n % 2 == 1 else 0.5 * (sv[mid - 1] + sv[mid])
    return [(n, s, mean, sd, sv[0], med, sv[-1])]


def py_csj_array_weighted_sum(doc, val_key, weight_key):
    if doc is None or val_key is None or weight_key is None:
        return None
    if not isinstance(doc, list):
        return None
    total = 0.0
    cnt = 0
    for elem in doc:
        if isinstance(elem, dict):
            vj, ok1 = _find_path(elem, val_key)
            wj, ok2 = _find_path(elem, weight_key)
            if ok1 and ok2:
                v = _to_f64(vj)
                w = _to_f64(wj)
                if v is not None and w is not None:
                    total += v * w
                    cnt += 1
    return total if cnt > 0 else None


def py_csj_array_group_sum(doc, group_key, val_key):
    if doc is None or group_key is None or val_key is None:
        return None
    if not isinstance(doc, list):
        return None
    acc = defaultdict(float)
    for elem in doc:
        if isinstance(elem, dict):
            gj, ok1 = _find_path(elem, group_key)
            vj, ok2 = _find_path(elem, val_key)
            if ok1 and ok2:
                g = _to_group_str(gj)
                v = _to_f64(vj)
                if g is not None and v is not None:
                    acc[g] += v
    return {k: acc[k] for k in sorted(acc.keys()) if math.isfinite(acc[k])}


def _val_eq(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        if set(a.keys()) != set(b.keys()):
            return False
        return all(_val_eq(a[k], b[k]) for k in a)
    if isinstance(a, list):
        if len(a) != len(b):
            return False
        return all(_val_eq(x, y) for x, y in zip(a, b))
    return a == b


def _diff_rec(path, old, new, out):
    if _val_eq(old, new):
        return
    if isinstance(old, dict) and isinstance(new, dict):
        for k in sorted(set(old.keys()) | set(new.keys())):
            child = f"{path}.{k}"
            if k in old and k in new:
                _diff_rec(child, old[k], new[k], out)
            elif k in old:
                out.append((child, "removed", old[k], None))
            else:
                out.append((child, "added", None, new[k]))
    elif isinstance(old, list) and isinstance(new, list):
        m = max(len(old), len(new))
        for i in range(m):
            child = f"{path}[{i}]"
            if i < len(old) and i < len(new):
                _diff_rec(child, old[i], new[i], out)
            elif i < len(old):
                out.append((child, "removed", old[i], None))
            else:
                out.append((child, "added", None, new[i]))
    else:
        out.append((path, "changed", old, new))


def py_csj_diff(old_doc, new_doc):
    if old_doc is None or new_doc is None:
        return []
    out = []
    _diff_rec("$", old_doc, new_doc, out)
    return out


def py_csj_diff_summary(old_doc, new_doc):
    if old_doc is None or new_doc is None:
        return []
    diffs = py_csj_diff(old_doc, new_doc)
    added = sum(1 for d in diffs if d[1] == "added")
    removed = sum(1 for d in diffs if d[1] == "removed")
    changed = sum(1 for d in diffs if d[1] == "changed")
    total = added + removed + changed
    return [(added, removed, changed, total, total == 0)]


def py_csj_changed_keys(old_doc, new_doc):
    if old_doc is None or new_doc is None:
        return None
    if not isinstance(old_doc, dict) or not isinstance(new_doc, dict):
        return []
    out = []
    for k in sorted(set(old_doc.keys()) | set(new_doc.keys())):
        if (k in old_doc) != (k in new_doc) or not _val_eq(old_doc[k], new_doc[k]):
            out.append(k)
    return out


def py_csj_deep_merge(base, patch):
    if base is None or patch is None:
        return None
    if isinstance(base, dict) and isinstance(patch, dict):
        out = dict(base)
        for k, pv in patch.items():
            if k in out:
                out[k] = py_csj_deep_merge(out[k], pv)
            else:
                out[k] = pv
        return out
    return patch


def py_csj_strip_nulls_deep(doc, strip_array_nulls=True):
    if doc is None or strip_array_nulls is None:
        return None
    if isinstance(doc, dict):
        return {k: py_csj_strip_nulls_deep(v, strip_array_nulls) for k, v in doc.items() if v is not None}
    if isinstance(doc, list):
        return [
            py_csj_strip_nulls_deep(v, strip_array_nulls)
            for v in doc
            if not (strip_array_nulls and v is None)
        ]
    return doc


def _is_empty(v):
    return v is None or v == "" or v == [] or v == {}


def py_csj_strip_empty(doc):
    if doc is None:
        return None
    if isinstance(doc, dict):
        out = {}
        for k, v in doc.items():
            c = py_csj_strip_empty(v)
            if not _is_empty(c):
                out[k] = c
        return out
    if isinstance(doc, list):
        out = []
        for v in doc:
            c = py_csj_strip_empty(v)
            if not _is_empty(c):
                out.append(c)
        return out
    return doc


def py_csj_pick(doc, keys):
    if doc is None or keys is None:
        return None
    if any(k is None for k in keys):
        return ("ERROR", "array contains NULL")
    if not isinstance(doc, dict):
        return doc
    keep = set(keys)
    return {k: v for k, v in doc.items() if k in keep}


def py_csj_omit(doc, keys):
    if doc is None or keys is None:
        return None
    if any(k is None for k in keys):
        return ("ERROR", "array contains NULL")
    if not isinstance(doc, dict):
        return doc
    drop = set(keys)
    return {k: v for k, v in doc.items() if k not in drop}


def _flatten_rec(prefix, val, sep, out):
    if isinstance(val, dict) and len(val) > 0:
        for k in sorted(val.keys()):
            nxt = k if prefix == "" else f"{prefix}{sep}{k}"
            _flatten_rec(nxt, val[k], sep, out)
    else:
        out[prefix] = val


def py_csj_flatten(doc, sep="."):
    if doc is None or sep is None:
        return None
    if not isinstance(doc, dict):
        return doc
    out = {}
    _flatten_rec("", doc, sep, out)
    return out


def py_csj_max_depth(doc):
    if doc is None:
        return None
    if isinstance(doc, dict):
        return 1 if not doc else 1 + max(py_csj_max_depth(v) for v in doc.values())
    if isinstance(doc, list):
        return 1 if not doc else 1 + max(py_csj_max_depth(v) for v in doc)
    return 0


# =========================================================================
# SQL formatting & comparison helpers
# =========================================================================

def sql_lit_jsonb(raw_json):
    if raw_json is None:
        return "NULL::jsonb"
    esc = raw_json.replace("'", "''")
    return f"'{esc}'::jsonb"


def float_close(a, b, atol=1e-9, rtol=1e-11):
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return abs(float(a) - float(b)) <= atol + rtol * max(abs(float(a)), abs(float(b)))


def json_close(a, b, float_tol=False):
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if float_tol:
            return float_close(a, b)
        return float_close(a, b) if (isinstance(a, float) or isinstance(b, float)) else a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        if set(a.keys()) != set(b.keys()):
            return False
        return all(json_close(a[k], b[k], float_tol=float_tol) for k in a)
    if isinstance(a, list):
        if len(a) != len(b):
            return False
        return all(json_close(x, y, float_tol=float_tol) for x, y in zip(a, b))
    return a == b


def run_pg_query(psql, host, port, db, sql_expr, kind):
    """Execute one expression returning JSON-encoded result or ERROR marker."""
    if kind == "table":
        q = f"SELECT COALESCE(json_agg(t), '[]'::json)::text FROM ({sql_expr}) t;"
    elif kind == "scalar_jsonb":
        q = f"SELECT CASE WHEN v IS NULL THEN '__SQL_NULL__' ELSE v::text END FROM (SELECT ({sql_expr}) AS v) t;"
    else:
        q = f"SELECT CASE WHEN v IS NULL THEN '__SQL_NULL__' ELSE to_json(v)::text END FROM (SELECT ({sql_expr}) AS v) t;"

    full_sql = "SET statement_timeout = '60s';\nSET temp_file_limit = '512MB';\n" + q
    cmd = [psql, "-X", "-q", "-t", "-A", "-v", "ON_ERROR_STOP=1", "-h", host, "-p", str(port), "-d", db]
    proc = subprocess.run(cmd, input=full_sql, text=True, capture_output=True)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip().splitlines()[0] if (proc.stderr or proc.stdout).strip() else "ERROR"
        return ("ERROR", err)
    out = proc.stdout.strip()
    if out == "__SQL_NULL__":
        return None
    return json.loads(out)


def compare_result(kind, exp, got):
    if isinstance(exp, tuple) and len(exp) == 2 and exp[0] == "ERROR":
        return isinstance(got, tuple) and len(got) == 2 and got[0] == "ERROR"
    if isinstance(got, tuple) and len(got) == 2 and got[0] == "ERROR":
        return False
    if exp is None or got is None:
        return exp is None and got is None
    if kind == "float":
        return float_close(exp, got)
    if kind == "float_arr":
        if not isinstance(got, list) or len(exp) != len(got):
            return False
        return all(float_close(x, y) for x, y in zip(exp, got))
    if kind == "group_jsonb":
        return json_close(exp, got, float_tol=True)
    if kind == "scalar_jsonb":
        return json_close(exp, got, float_tol=False)
    if kind == "stats_table":
        if not isinstance(got, list) or len(exp) != len(got):
            return False
        for er, gr in zip(exp, got):
            cols = ["n", "sum", "mean", "stddev_samp", "min", "median", "max"]
            if er[0] != gr["n"]:
                return False
            for idx, col in enumerate(cols[1:], start=1):
                if not float_close(er[idx], gr[col]):
                    return False
        return True
    if kind == "diff_table":
        if not isinstance(got, list) or len(exp) != len(got):
            return False
        for er, gr in zip(exp, got):
            if er[0] != gr["path"] or er[1] != gr["op"]:
                return False
            if not json_close(er[2], gr["old_val"]) or not json_close(er[3], gr["new_val"]):
                return False
        return True
    if kind == "diff_summary_table":
        if not isinstance(got, list) or len(exp) != len(got):
            return False
        for er, gr in zip(exp, got):
            if (er[0], er[1], er[2], er[3], er[4]) != (
                gr["added"], gr["removed"], gr["changed"], gr["total_diffs"], gr["is_equal"]
            ):
                return False
        return True
    return exp == got


# =========================================================================
# Test cases (all 19 functions, 84 cases)
# =========================================================================

def build_cases():
    cases = []

    def add(fn, name, sql_tpl, kind, expected):
        cases.append((fn, name, sql_tpl, kind, expected))

    arr_basic = '[{"price":120,"qty":2,"meta":{"cost":80}},{"price":250,"qty":1,"meta":{"cost":140}},{"price":90,"qty":3,"meta":{"cost":50}}]'
    arr_mixed = '[{"price":10},{"price":"20"},{"price":null},{"price":true},{"price":[]},{"price":{}},42,"str",null,{"other":5},{"price":-3.5},{"price":0},{"price":1e400}]'
    arr_nested = '[{"a":{"b":{"c":1.5}}},{"a":{"b":{"c":2.5}}},{"a":{"b":"nope"}},{"a":[10,20]},{"a":{"0":99}}]'
    arr_single = '[{"v":42.5}]'
    arr_even = '[{"v":10},{"v":20},{"v":30},{"v":40}]'
    arr_empty_key = '[{"":42},{"":8}]'

    j_basic = json.loads(arr_basic)
    j_mixed = json.loads(arr_mixed)
    j_nested = json.loads(arr_nested)
    j_single = json.loads(arr_single)
    j_even = json.loads(arr_even)
    j_ekey = json.loads(arr_empty_key)

    # 1. csj_array_count (8 cases)
    add("csj_array_count", "basic", f"{{S}}.csj_array_count({sql_lit_jsonb(arr_basic)}, 'price')", "scalar", py_csj_array_count(j_basic, "price"))
    add("csj_array_count", "nested", f"{{S}}.csj_array_count({sql_lit_jsonb(arr_nested)}, 'a.b.c')", "scalar", py_csj_array_count(j_nested, "a.b.c"))
    add("csj_array_count", "array_not_object_path", f"{{S}}.csj_array_count({sql_lit_jsonb(arr_nested)}, 'a.0')", "scalar", py_csj_array_count(j_nested, "a.0"))
    add("csj_array_count", "mixed_and_1e400", f"{{S}}.csj_array_count({sql_lit_jsonb(arr_mixed)}, 'price')", "scalar", py_csj_array_count(j_mixed, "price"))
    add("csj_array_count", "empty_array", "{S}.csj_array_count('[]'::jsonb, 'price')", "scalar", 0)
    add("csj_array_count", "non_array_obj", "{S}.csj_array_count('{\"price\":1}'::jsonb, 'price')", "scalar", None)
    add("csj_array_count", "null_doc", "{S}.csj_array_count(NULL::jsonb, 'price')", "scalar", None)
    add("csj_array_count", "null_key", "{S}.csj_array_count('[]'::jsonb, NULL::text)", "scalar", None)

    # 2. csj_array_sum (6 cases)
    add("csj_array_sum", "basic", f"{{S}}.csj_array_sum({sql_lit_jsonb(arr_basic)}, 'price')", "float", py_csj_array_sum(j_basic, "price"))
    add("csj_array_sum", "nested", f"{{S}}.csj_array_sum({sql_lit_jsonb(arr_basic)}, 'meta.cost')", "float", py_csj_array_sum(j_basic, "meta.cost"))
    add("csj_array_sum", "mixed_1e400", f"{{S}}.csj_array_sum({sql_lit_jsonb(arr_mixed)}, 'price')", "float", py_csj_array_sum(j_mixed, "price"))
    add("csj_array_sum", "empty_key", f"{{S}}.csj_array_sum({sql_lit_jsonb(arr_empty_key)}, '')", "float", py_csj_array_sum(j_ekey, ""))
    add("csj_array_sum", "no_match", "{S}.csj_array_sum('[{\"x\":1}]'::jsonb, 'price')", "float", None)
    add("csj_array_sum", "non_array", "{S}.csj_array_sum('42'::jsonb, 'price')", "float", None)

    # 3. csj_array_avg (3 cases)
    add("csj_array_avg", "basic", f"{{S}}.csj_array_avg({sql_lit_jsonb(arr_basic)}, 'price')", "float", py_csj_array_avg(j_basic, "price"))
    add("csj_array_avg", "mixed", f"{{S}}.csj_array_avg({sql_lit_jsonb(arr_mixed)}, 'price')", "float", py_csj_array_avg(j_mixed, "price"))
    add("csj_array_avg", "empty", "{S}.csj_array_avg('[]'::jsonb, 'price')", "float", None)

    # 4. csj_array_min (3 cases)
    add("csj_array_min", "basic", f"{{S}}.csj_array_min({sql_lit_jsonb(arr_basic)}, 'price')", "float", py_csj_array_min(j_basic, "price"))
    add("csj_array_min", "negative", f"{{S}}.csj_array_min({sql_lit_jsonb(arr_mixed)}, 'price')", "float", py_csj_array_min(j_mixed, "price"))
    add("csj_array_min", "non_array", "{S}.csj_array_min('null'::jsonb, 'price')", "float", None)

    # 5. csj_array_max (3 cases)
    add("csj_array_max", "basic", f"{{S}}.csj_array_max({sql_lit_jsonb(arr_basic)}, 'price')", "float", py_csj_array_max(j_basic, "price"))
    add("csj_array_max", "mixed", f"{{S}}.csj_array_max({sql_lit_jsonb(arr_mixed)}, 'price')", "float", py_csj_array_max(j_mixed, "price"))
    add("csj_array_max", "empty", "{S}.csj_array_max('[]'::jsonb, 'price')", "float", None)

    # 6. csj_array_stats (6 cases)
    add("csj_array_stats", "odd_n", f"SELECT * FROM {{S}}.csj_array_stats({sql_lit_jsonb(arr_basic)}, 'price')", "stats_table", py_csj_array_stats(j_basic, "price"))
    add("csj_array_stats", "even_n", f"SELECT * FROM {{S}}.csj_array_stats({sql_lit_jsonb(arr_even)}, 'v')", "stats_table", py_csj_array_stats(j_even, "v"))
    add("csj_array_stats", "single_n_null_stddev", f"SELECT * FROM {{S}}.csj_array_stats({sql_lit_jsonb(arr_single)}, 'v')", "stats_table", py_csj_array_stats(j_single, "v"))
    add("csj_array_stats", "nested_path", f"SELECT * FROM {{S}}.csj_array_stats({sql_lit_jsonb(arr_basic)}, 'meta.cost')", "stats_table", py_csj_array_stats(j_basic, "meta.cost"))
    add("csj_array_stats", "empty_zero_rows", "SELECT * FROM {S}.csj_array_stats('[]'::jsonb, 'v')", "stats_table", [])
    add("csj_array_stats", "non_array_zero_rows", "SELECT * FROM {S}.csj_array_stats('{\"v\":1}'::jsonb, 'v')", "stats_table", [])

    # 7. csj_array_weighted_sum (4 cases)
    add("csj_array_weighted_sum", "basic", f"{{S}}.csj_array_weighted_sum({sql_lit_jsonb(arr_basic)}, 'price', 'qty')", "float", py_csj_array_weighted_sum(j_basic, "price", "qty"))
    arr_w_partial = '[{"v":10,"w":2},{"v":5},{"w":3},{"v":"x","w":4},{"v":2.5,"w":-4}]'
    add("csj_array_weighted_sum", "partial_missing", f"{{S}}.csj_array_weighted_sum({sql_lit_jsonb(arr_w_partial)}, 'v', 'w')", "float", py_csj_array_weighted_sum(json.loads(arr_w_partial), "v", "w"))
    add("csj_array_weighted_sum", "no_pair", "{S}.csj_array_weighted_sum('[{\"v\":10}]'::jsonb, 'v', 'w')", "float", None)
    add("csj_array_weighted_sum", "non_array", "{S}.csj_array_weighted_sum('{}'::jsonb, 'v', 'w')", "float", None)

    # 8. csj_array_group_sum (3 cases)
    arr_grp = '[{"cat":"茶飲","price":65},{"cat":"點心","price":90},{"cat":"茶飲","price":55},{"cat":1,"price":10},{"cat":1.0,"price":5},{"cat":1.5,"price":2.5},{"cat":true,"price":3},{"cat":false,"price":4},{"cat":null,"price":99},{"cat":[1],"price":99},{"cat":-0.0,"price":1}]'
    add("csj_array_group_sum", "cjk_and_types", f"{{S}}.csj_array_group_sum({sql_lit_jsonb(arr_grp)}, 'cat', 'price')", "group_jsonb", py_csj_array_group_sum(json.loads(arr_grp), "cat", "price"))
    add("csj_array_group_sum", "empty_array", "{S}.csj_array_group_sum('[]'::jsonb, 'cat', 'price')", "group_jsonb", {})
    add("csj_array_group_sum", "non_array", "{S}.csj_array_group_sum('{\"cat\":\"a\",\"price\":1}'::jsonb, 'cat', 'price')", "group_jsonb", None)

    # 9. csj_array_extract_f64 (4 cases)
    add("csj_array_extract_f64", "basic", f"{{S}}.csj_array_extract_f64({sql_lit_jsonb(arr_basic)}, 'price')", "float_arr", py_csj_array_extract_f64(j_basic, "price"))
    add("csj_array_extract_f64", "mixed", f"{{S}}.csj_array_extract_f64({sql_lit_jsonb(arr_mixed)}, 'price')", "float_arr", py_csj_array_extract_f64(j_mixed, "price"))
    add("csj_array_extract_f64", "empty_array", "{S}.csj_array_extract_f64('[]'::jsonb, 'price')", "float_arr", [])
    add("csj_array_extract_f64", "non_array", "{S}.csj_array_extract_f64('123'::jsonb, 'price')", "float_arr", None)

    # 10. csj_diff (7 cases)
    d1_old = '{"name":"A","price":100,"tags":["x","y"],"meta":{"active":true,"drop":1}}'
    d1_new = '{"name":"A","price":120,"tags":["x","z","w"],"meta":{"active":true,"tier":2}}'
    add("csj_diff", "nested_obj_and_arr", f"SELECT * FROM {{S}}.csj_diff({sql_lit_jsonb(d1_old)}, {sql_lit_jsonb(d1_new)})", "diff_table", py_csj_diff(json.loads(d1_old), json.loads(d1_new)))
    add("csj_diff", "equal", f"SELECT * FROM {{S}}.csj_diff({sql_lit_jsonb(d1_old)}, {sql_lit_jsonb(d1_old)})", "diff_table", [])
    add("csj_diff", "arr_shrink", "SELECT * FROM {S}.csj_diff('[1,2,3]'::jsonb, '[1]'::jsonb)", "diff_table", py_csj_diff([1, 2, 3], [1]))
    add("csj_diff", "type_change", "SELECT * FROM {S}.csj_diff('{\"a\":1}'::jsonb, '{\"a\":[1]}'::jsonb)", "diff_table", py_csj_diff({"a": 1}, {"a": [1]}))
    add("csj_diff", "int_vs_float", "SELECT * FROM {S}.csj_diff('{\"a\":1}'::jsonb, '{\"a\":1.0}'::jsonb)", "diff_table", py_csj_diff({"a": 1}, {"a": 1.0}))
    add("csj_diff", "scalar_root", "SELECT * FROM {S}.csj_diff('1'::jsonb, '2'::jsonb)", "diff_table", py_csj_diff(1, 2))
    add("csj_diff", "null_arg", "SELECT * FROM {S}.csj_diff(NULL::jsonb, '{}'::jsonb)", "diff_table", [])

    # 11. csj_diff_summary (3 cases)
    add("csj_diff_summary", "mixed", f"SELECT * FROM {{S}}.csj_diff_summary({sql_lit_jsonb(d1_old)}, {sql_lit_jsonb(d1_new)})", "diff_summary_table", py_csj_diff_summary(json.loads(d1_old), json.loads(d1_new)))
    add("csj_diff_summary", "equal", "SELECT * FROM {S}.csj_diff_summary('{\"a\":1}'::jsonb, '{\"a\":1}'::jsonb)", "diff_summary_table", py_csj_diff_summary({"a": 1}, {"a": 1}))
    add("csj_diff_summary", "null_arg", "SELECT * FROM {S}.csj_diff_summary(NULL::jsonb, '{}'::jsonb)", "diff_summary_table", [])

    # 12. csj_changed_keys (5 cases)
    add("csj_changed_keys", "basic", f"{{S}}.csj_changed_keys({sql_lit_jsonb(d1_old)}, {sql_lit_jsonb(d1_new)})", "scalar", py_csj_changed_keys(json.loads(d1_old), json.loads(d1_new)))
    add("csj_changed_keys", "null_vs_missing", "{S}.csj_changed_keys('{\"a\":null,\"b\":1}'::jsonb, '{\"b\":1}'::jsonb)", "scalar", py_csj_changed_keys({"a": None, "b": 1}, {"b": 1}))
    add("csj_changed_keys", "int_vs_float", "{S}.csj_changed_keys('{\"a\":1}'::jsonb, '{\"a\":1.0}'::jsonb)", "scalar", py_csj_changed_keys({"a": 1}, {"a": 1.0}))
    add("csj_changed_keys", "non_object", "{S}.csj_changed_keys('[1]'::jsonb, '[2]'::jsonb)", "scalar", [])
    add("csj_changed_keys", "null_arg", "{S}.csj_changed_keys(NULL::jsonb, '{}'::jsonb)", "scalar", None)

    # 13. csj_deep_merge (4 cases)
    m_base = '{"a":{"x":1,"y":2},"b":[1,2],"c":"keep"}'
    m_patch = '{"a":{"y":20,"z":30},"b":[9],"d":null}'
    add("csj_deep_merge", "nested", f"{{S}}.csj_deep_merge({sql_lit_jsonb(m_base)}, {sql_lit_jsonb(m_patch)})", "scalar_jsonb", py_csj_deep_merge(json.loads(m_base), json.loads(m_patch)))
    add("csj_deep_merge", "non_obj_override", "{S}.csj_deep_merge('{\"a\":1}'::jsonb, '[1,2]'::jsonb)", "scalar_jsonb", [1, 2])
    add("csj_deep_merge", "empty_objs", "{S}.csj_deep_merge('{}'::jsonb, '{}'::jsonb)", "scalar_jsonb", {})
    add("csj_deep_merge", "null_arg", "{S}.csj_deep_merge(NULL::jsonb, '{}'::jsonb)", "scalar_jsonb", None)

    # 14. csj_strip_nulls_deep (4 cases)
    sn_doc = '{"a":1,"b":null,"c":{"d":null,"e":2,"f":[]},"g":[1,null,{"x":null,"y":3},null]}'
    add("csj_strip_nulls_deep", "default_true", f"{{S}}.csj_strip_nulls_deep({sql_lit_jsonb(sn_doc)})", "scalar_jsonb", py_csj_strip_nulls_deep(json.loads(sn_doc), True))
    add("csj_strip_nulls_deep", "keep_array_nulls", f"{{S}}.csj_strip_nulls_deep({sql_lit_jsonb(sn_doc)}, false)", "scalar_jsonb", py_csj_strip_nulls_deep(json.loads(sn_doc), False))
    add("csj_strip_nulls_deep", "scalar_int", "{S}.csj_strip_nulls_deep('42'::jsonb)", "scalar_jsonb", 42)
    add("csj_strip_nulls_deep", "null_arg", "{S}.csj_strip_nulls_deep(NULL::jsonb)", "scalar_jsonb", None)

    # 15. csj_strip_empty (4 cases)
    se_doc = '{"a":"","b":[],"c":{},"d":{"e":null,"f":[""]},"g":[1,"",{},[],{"k":null},"ok"],"keep":0,"flag":false}'
    add("csj_strip_empty", "cascading", f"{{S}}.csj_strip_empty({sql_lit_jsonb(se_doc)})", "scalar_jsonb", py_csj_strip_empty(json.loads(se_doc)))
    add("csj_strip_empty", "top_all_empty_obj", "{S}.csj_strip_empty('{\"a\":null,\"b\":\"\"}'::jsonb)", "scalar_jsonb", {})
    add("csj_strip_empty", "top_all_empty_arr", "{S}.csj_strip_empty('[null,\"\",{}]'::jsonb)", "scalar_jsonb", [])
    add("csj_strip_empty", "scalar_empty_str", "{S}.csj_strip_empty('\"\"'::jsonb)", "scalar_jsonb", "")

    # 16. csj_pick (5 cases)
    pk_doc = '{"id":1,"name":"穿山甲","secret":"xxx","nested":{"a":1}}'
    add("csj_pick", "basic", f"{{S}}.csj_pick({sql_lit_jsonb(pk_doc)}, ARRAY['id','name','missing'])", "scalar_jsonb", py_csj_pick(json.loads(pk_doc), ["id", "name", "missing"]))
    add("csj_pick", "empty_keys", f"{{S}}.csj_pick({sql_lit_jsonb(pk_doc)}, '{{}}'::text[])", "scalar_jsonb", {})
    add("csj_pick", "non_object", "{S}.csj_pick('[1,2]'::jsonb, ARRAY['a'])", "scalar_jsonb", [1, 2])
    add("csj_pick", "null_in_keys_error", f"{{S}}.csj_pick({sql_lit_jsonb(pk_doc)}, ARRAY['id', NULL]::text[])", "scalar_jsonb", ("ERROR", "array contains NULL"))
    add("csj_pick", "null_arg", "{S}.csj_pick(NULL::jsonb, ARRAY['a'])", "scalar_jsonb", None)

    # 17. csj_omit (4 cases)
    add("csj_omit", "basic", f"{{S}}.csj_omit({sql_lit_jsonb(pk_doc)}, ARRAY['secret','missing'])", "scalar_jsonb", py_csj_omit(json.loads(pk_doc), ["secret", "missing"]))
    add("csj_omit", "empty_keys", f"{{S}}.csj_omit({sql_lit_jsonb(pk_doc)}, '{{}}'::text[])", "scalar_jsonb", json.loads(pk_doc))
    add("csj_omit", "non_object", "{S}.csj_omit('\"hi\"'::jsonb, ARRAY['a'])", "scalar_jsonb", "hi")
    add("csj_omit", "null_in_keys_error", f"{{S}}.csj_omit({sql_lit_jsonb(pk_doc)}, ARRAY['secret', NULL]::text[])", "scalar_jsonb", ("ERROR", "array contains NULL"))

    # 18. csj_flatten (6 cases)
    fl_doc = '{"order":{"id":101,"items":[{"sku":"A1","qty":2}],"empty":{}},"top":"ok"}'
    add("csj_flatten", "default_dot", f"{{S}}.csj_flatten({sql_lit_jsonb(fl_doc)})", "scalar_jsonb", py_csj_flatten(json.loads(fl_doc), "."))
    add("csj_flatten", "custom_slash", f"{{S}}.csj_flatten({sql_lit_jsonb(fl_doc)}, '/')", "scalar_jsonb", py_csj_flatten(json.loads(fl_doc), "/"))
    add("csj_flatten", "empty_obj", "{S}.csj_flatten('{}'::jsonb)", "scalar_jsonb", py_csj_flatten({}, "."))
    add("csj_flatten", "collision_order", "{S}.csj_flatten('{\"a\":{\"b\":1},\"a.b\":2}'::jsonb)", "scalar_jsonb", py_csj_flatten({"a": {"b": 1}, "a.b": 2}, "."))
    add("csj_flatten", "non_object", "{S}.csj_flatten('[1,2]'::jsonb)", "scalar_jsonb", [1, 2])
    add("csj_flatten", "null_arg", "{S}.csj_flatten(NULL::jsonb)", "scalar_jsonb", None)

    # 19. csj_max_depth (6 cases)
    add("csj_max_depth", "scalar_int", "{S}.csj_max_depth('42'::jsonb)", "scalar", 0)
    add("csj_max_depth", "scalar_null", "{S}.csj_max_depth('null'::jsonb)", "scalar", 0)
    add("csj_max_depth", "empty_obj", "{S}.csj_max_depth('{}'::jsonb)", "scalar", 1)
    add("csj_max_depth", "empty_arr", "{S}.csj_max_depth('[]'::jsonb)", "scalar", 1)
    add("csj_max_depth", "nested_mixed", "{S}.csj_max_depth('{\"a\":{\"b\":[{\"c\":1},[]]}}'::jsonb)", "scalar", 4)
    add("csj_max_depth", "null_arg", "{S}.csj_max_depth(NULL::jsonb)", "scalar", None)

    return cases


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--psql", required=True)
    ap.add_argument("--host", required=True)
    ap.add_argument("--port", required=True, type=int)
    ap.add_argument("--db", required=True)
    ap.add_argument("--rust-schema", default="public")
    ap.add_argument("--port-schema", default="chuanshanjia_portable")
    ap.add_argument("--outdir", required=True)
    ap.add_argument("--tag", default="chuanshanjia")
    args = ap.parse_args()

    os.makedirs(args.outdir, exist_ok=True)
    cases = build_cases()
    has_rust = args.rust_schema.lower() != "none"

    stats = defaultdict(lambda: [0, 0, 0, 0])  # [total, py_rust_ok, py_port_ok, rust_port_ok]
    failures = []

    for fn, name, sql_tpl, kind, expected in cases:
        pg_kind = "table" if kind.endswith("_table") else ("scalar_jsonb" if kind in ("scalar_jsonb", "group_jsonb") else "scalar")
        port_res = run_pg_query(args.psql, args.host, args.port, args.db, sql_tpl.replace("{S}", args.port_schema), pg_kind)
        py_port_ok = compare_result(kind, expected, port_res)

        if has_rust:
            rust_res = run_pg_query(args.psql, args.host, args.port, args.db, sql_tpl.replace("{S}", args.rust_schema), pg_kind)
            py_rust_ok = compare_result(kind, expected, rust_res)
            rust_port_ok = (py_rust_ok and py_port_ok) if not (isinstance(expected, tuple) and expected[0] == "ERROR") else (
                isinstance(rust_res, tuple) and rust_res[0] == "ERROR" and isinstance(port_res, tuple) and port_res[0] == "ERROR"
            )
            if not py_rust_ok:
                failures.append(("py_vs_rust", fn, name, repr(expected), repr(rust_res)))
            if not rust_port_ok:
                failures.append(("rust_vs_portable", fn, name, repr(rust_res), repr(port_res)))
        else:
            py_rust_ok = True
            rust_port_ok = True

        if not py_port_ok:
            failures.append(("py_vs_portable", fn, name, repr(expected), repr(port_res)))

        st = stats[fn]
        st[0] += 1
        if py_rust_ok:
            st[1] += 1
        if py_port_ok:
            st[2] += 1
        if rust_port_ok:
            st[3] += 1

    sum_path = os.path.join(args.outdir, f"oracle_{args.tag}_summary.tsv")
    fail_path = os.path.join(args.outdir, f"oracle_{args.tag}_failures.tsv")

    tot = [0, 0, 0, 0]
    with open(sum_path, "w", encoding="utf-8") as f:
        f.write("function\tcases\tpy_vs_rust_pass\tpy_vs_portable_pass\trust_vs_portable_pass\n")
        for fn in sorted(stats.keys()):
            st = stats[fn]
            for i in range(4):
                tot[i] += st[i]
            f.write(f"{fn}\t{st[0]}\t{st[1]}\t{st[2]}\t{st[3]}\n")
        f.write(f"TOTAL\t{tot[0]}\t{tot[1]}\t{tot[2]}\t{tot[3]}\n")

    with open(fail_path, "w", encoding="utf-8") as f:
        f.write("kind\tfunction\tcase\texpected\tgot\n")
        for row in failures:
            f.write("\t".join(row) + "\n")

    print(f"ORACLE {args.tag}: cases={tot[0]} py_vs_rust={tot[1]}/{tot[0]} py_vs_portable={tot[2]}/{tot[0]} rust_vs_portable={tot[3]}/{tot[0]} failures={len(failures)}")
    if failures:
        for row in failures[:20]:
            print("  FAIL:", row)
        sys.exit(1)


if __name__ == "__main__":
    main()
