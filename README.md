# chuanshanjia_portable (穿山甲可攜版)

[![PostgreSQL 14-19 tests](https://github.com/bunko666-cloud/chuanshanjia_portable/actions/workflows/test.yml/badge.svg)](https://github.com/bunko666-cloud/chuanshanjia_portable/actions/workflows/test.yml)

Pure SQL + PL/pgSQL portable edition of [chuanshanjia (穿山甲)](https://github.com/bunko666-cloud/chuanshanjia) v0.1.0 — JSONB object-array statistics, recursive `jsonb_diff`, deep merge, sanitization, flattening, and schema depth inspection for PostgreSQL 14–19.

Designed for managed PostgreSQL services (**Amazon RDS**, **Aurora**, **Google Cloud SQL**, **Azure Database for PostgreSQL**, **Supabase**, **Neon**) where native C/Rust `.so` extensions cannot be uploaded. Zero external dependencies: only stock PostgreSQL `LANGUAGE sql` and `LANGUAGE plpgsql`.

![chuanshanjia hero](assets/chuanshanjia-hero.png)

## What Is Included (100% Public API Parity with chuanshanjia 0.1.0)

All **19 public functions** match Rust `chuanshanjia` 0.1.0 (`9e26b78`) in name, parameter names/types, defaults, return type, `IMMUTABLE`, `STRICT`, and `PARALLEL SAFE`:

| Group | Function | Signature | Description |
|---|---|---|---|
| **Array Stats** | `csj_array_count` | `(doc jsonb, key text) -> bigint` | Count finite numeric values at `key` (or dot-separated nested object path) |
| | `csj_array_sum` | `(doc jsonb, key text) -> double precision` | Sum finite numeric values across array objects |
| | `csj_array_avg` | `(doc jsonb, key text) -> double precision` | Mean of finite numeric values |
| | `csj_array_min` | `(doc jsonb, key text) -> double precision` | Minimum finite numeric value |
| | `csj_array_max` | `(doc jsonb, key text) -> double precision` | Maximum finite numeric value |
| | `csj_array_stats` | `(doc jsonb, key text) -> TABLE(n, sum, mean, stddev_samp, min, median, max)` | One-shot summary statistics (0 rows if empty / non-array) |
| | `csj_array_weighted_sum` | `(doc jsonb, val_key text, weight_key text) -> double precision` | Weighted sum `Σ (v × w)` over objects having both finite numbers |
| | `csj_array_group_sum` | `(doc jsonb, group_key text, val_key text) -> jsonb` | Group-by sum returning a JSONB object keyed by string/bool/number |
| | `csj_array_extract_f64` | `(doc jsonb, key text) -> double precision[]` | Extract finite numeric values into a `double precision[]` |
| **Diff & Audit** | `csj_diff` | `(old_doc jsonb, new_doc jsonb) -> TABLE(path, op, old_val, new_val)` | Recursive JSONB diff emitting `added` / `removed` / `changed` rows |
| | `csj_diff_summary` | `(old_doc jsonb, new_doc jsonb) -> TABLE(added, removed, changed, total_diffs, is_equal)` | Aggregated diff counts and equality flag |
| | `csj_changed_keys` | `(old_doc jsonb, new_doc jsonb) -> text[]` | Sorted top-level keys that differ between two JSONB objects |
| **Merge & Clean** | `csj_deep_merge` | `(base jsonb, patch jsonb) -> jsonb` | Recursive object merge (non-object / array replaced by `patch`) |
| | `csj_strip_nulls_deep` | `(doc jsonb, strip_array_nulls boolean DEFAULT true) -> jsonb` | Recursively remove JSON `null` fields (and optionally array `null`s) |
| | `csj_strip_empty` | `(doc jsonb) -> jsonb` | Bottom-up removal of `null`, `""`, `[]`, and `{}` |
| | `csj_pick` | `(doc jsonb, keys text[]) -> jsonb` | Keep only specified top-level keys from an object |
| | `csj_omit` | `(doc jsonb, keys text[]) -> jsonb` | Remove specified top-level keys from an object |
| **Flatten & Depth** | `csj_flatten` | `(doc jsonb, sep text DEFAULT '.') -> jsonb` | Flatten nested objects into single-level key/value pairs |
| | `csj_max_depth` | `(doc jsonb) -> integer` | Maximum nesting depth (`0` scalar, `1` empty container) |

## Installation (3 Ways)

### 1. Plain SQL (any managed PostgreSQL, no superuser needed)

```bash
psql -X -d your_db -f install_plain.sql
```

Installs into schema `chuanshanjia_portable`. To remove: `psql -X -d your_db -f uninstall_plain.sql`.

### 2. Filesystem `CREATE EXTENSION` (self-hosted PostgreSQL 14–19)

```bash
EXTDIR=$(pg_config --sharedir)/extension
sudo cp chuanshanjia_portable.control chuanshanjia_portable--0.1.0.sql "$EXTDIR/"
psql -X -d your_db -c "CREATE SCHEMA chuanshanjia_portable; CREATE EXTENSION chuanshanjia_portable SCHEMA chuanshanjia_portable;"
```

### 3. Trusted Language Extension (`pg_tle`, e.g. Amazon RDS / Aurora)

```bash
psql -X -d your_db -c "CREATE EXTENSION IF NOT EXISTS pg_tle;"
psql -X -d your_db -f pgtle_install_chuanshanjia_portable.sql
psql -X -d your_db -c "CREATE SCHEMA chuanshanjia_portable; CREATE EXTENSION chuanshanjia_portable SCHEMA chuanshanjia_portable;"
```

## Quick Example

```sql
SET search_path = chuanshanjia_portable, public;

SELECT * FROM csj_array_stats(
    '[{"price":120,"qty":2,"meta":{"cost":80}},{"price":250,"qty":1,"meta":{"cost":140}},{"price":90,"qty":3,"meta":{"cost":50}}]'::jsonb,
    'price'
);

SELECT csj_array_group_sum(
    '[{"cat":"茶飲","price":65},{"cat":"點心","price":90},{"cat":"茶飲","price":55}]'::jsonb,
    'cat', 'price'
);

SELECT * FROM csj_diff(
    '{"name":"A","price":100,"tags":["x","y"],"meta":{"active":true}}'::jsonb,
    '{"name":"A","price":120,"tags":["x","z"],"meta":{"active":true,"tier":2}}'::jsonb
);
```

## Verification

- **Catalog parity (PG 19)**: 19/19 public functions match Rust `chuanshanjia` 0.1.0 in arguments, return type, volatility (`IMMUTABLE`), `PARALLEL SAFE`, and `STRICT` (see `tests/07_compare_catalog.sql`).
- **3-way differential oracle (PG 19)**: Independent Python reference vs Rust `chuanshanjia` 0.1.0 vs `chuanshanjia_portable` 0.1.0 — **88/88 PASS**, 0 mismatches, 0 Rust bugs (`results/oracle_pg19_3way_summary.tsv`).
- **PG 14–19 × 3 install modes (18 combinations)**: `plain`, `fs`, and `pg_tle 1.5.3` + clean uninstall verified across PostgreSQL 14, 15, 16, 17, 18, and 19 (`results/local_matrix_pg14_19.tsv` and GitHub Actions CI).

## License & Contributors

Released under the **PostgreSQL License** (see [LICENSE](LICENSE)). See [CONTRIBUTORS.md](CONTRIBUTORS.md) for author credits.
