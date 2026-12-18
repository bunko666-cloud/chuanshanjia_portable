-- chuanshanjia_portable 0.1.0 plain psql installer (no extension directory access needed; no superuser needed if you may CREATE in the database)
-- Usage: psql -X -d YOURDB -f install_plain.sql
-- Creates schema "chuanshanjia_portable" and creates the functions there directly (not registered as an extension).
-- To use another schema name, replace the identifier chuanshanjia_portable below (schema name only) before running.
\set ON_ERROR_STOP on
BEGIN;
CREATE SCHEMA IF NOT EXISTS chuanshanjia_portable;
SET LOCAL search_path = chuanshanjia_portable, pg_catalog;

-- chuanshanjia_portable 0.1.0: pure SQL/PL/pgSQL portable edition of chuanshanjia 0.1.0
-- Same function names, signatures, defaults, volatility, strictness, and semantics as the Rust/pgrx chuanshanjia extension.
-- Runs on stock PostgreSQL 14-19 (LANGUAGE sql / plpgsql only), installable via install_plain.sql, CREATE EXTENSION, or pg_tle.


-- =========================================================================
-- Internal helpers (prefix chuanshanjia_portable_)
-- =========================================================================

-- Look up a key or dot-separated nested path strictly inside JSONB objects (never descending into JSON arrays).
CREATE FUNCTION chuanshanjia_portable.chuanshanjia_portable_find_path(obj jsonb, key_path text)
RETURNS jsonb
LANGUAGE plpgsql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
DECLARE
    cur   jsonb := obj;
    parts text[];
    seg   text;
BEGIN
    IF jsonb_typeof(cur) <> 'object' THEN
        RETURN NULL;
    END IF;
    IF position('.' IN key_path) = 0 THEN
        RETURN cur -> key_path;
    END IF;
    parts := string_to_array(key_path, '.');
    FOREACH seg IN ARRAY parts LOOP
        IF cur IS NULL OR jsonb_typeof(cur) <> 'object' THEN
            RETURN NULL;
        END IF;
        cur := cur -> seg;
    END LOOP;
    RETURN cur;
END;
$f$;

-- Convert a JSONB number to a finite double precision; returns NULL for non-numbers, NaN, Infinity, or out-of-range numbers (e.g. 1e400).
CREATE FUNCTION chuanshanjia_portable.chuanshanjia_portable_to_f64(jv jsonb)
RETURNS double precision
LANGUAGE plpgsql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
DECLARE
    x double precision;
BEGIN
    IF jsonb_typeof(jv) <> 'number' THEN
        RETURN NULL;
    END IF;
    BEGIN
        x := (jv #>> '{}')::double precision;
    EXCEPTION WHEN numeric_value_out_of_range THEN
        RETURN NULL;
    END;
    IF x IS NULL
       OR x = 'NaN'::double precision
       OR x = 'Infinity'::double precision
       OR x = '-Infinity'::double precision
    THEN
        RETURN NULL;
    END IF;
    RETURN x;
END;
$f$;

-- Convert a JSONB scalar (string, boolean, or finite number) to a group key string, matching Rust jbv_to_group_string.
CREATE FUNCTION chuanshanjia_portable.chuanshanjia_portable_to_group_str(jv jsonb)
RETURNS text
LANGUAGE plpgsql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
DECLARE
    t text := jsonb_typeof(jv);
    x double precision;
BEGIN
    IF t = 'string' THEN
        RETURN jv #>> '{}';
    ELSIF t = 'boolean' THEN
        RETURN CASE WHEN (jv #>> '{}') = 'true' THEN 'true' ELSE 'false' END;
    ELSIF t = 'number' THEN
        x := chuanshanjia_portable.chuanshanjia_portable_to_f64(jv);
        IF x IS NULL THEN
            RETURN NULL;
        END IF;
        IF x = trunc(x) AND abs(x) < 1e15 THEN
            RETURN (x::bigint)::text;
        END IF;
        RETURN x::text;
    ELSE
        RETURN NULL;
    END IF;
END;
$f$;

-- serde_json::Value-compatible equality (treats JSON integer 1 and JSON float 1.0 as distinct, matching Rust pgrx::JsonB).
CREATE FUNCTION chuanshanjia_portable.chuanshanjia_portable_val_eq(a jsonb, b jsonb)
RETURNS boolean
LANGUAGE plpgsql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
DECLARE
    ta text := jsonb_typeof(a);
    tb text := jsonb_typeof(b);
    len_a integer;
    len_b integer;
    i integer;
    k text;
    ka_cnt integer;
    kb_cnt integer;
    a_is_int boolean;
    b_is_int boolean;
BEGIN
    IF ta <> tb THEN
        RETURN false;
    END IF;
    IF ta = 'number' THEN
        a_is_int := ((a #>> '{}') ~ '^-?[0-9]+$');
        b_is_int := ((b #>> '{}') ~ '^-?[0-9]+$');
        IF a_is_int <> b_is_int THEN
            RETURN false;
        END IF;
        RETURN a = b;
    ELSIF ta = 'object' THEN
        SELECT count(*) INTO ka_cnt FROM jsonb_object_keys(a);
        SELECT count(*) INTO kb_cnt FROM jsonb_object_keys(b);
        IF ka_cnt <> kb_cnt THEN
            RETURN false;
        END IF;
        FOR k IN SELECT jsonb_object_keys(a) LOOP
            IF NOT (b ? k) THEN
                RETURN false;
            END IF;
            IF NOT chuanshanjia_portable.chuanshanjia_portable_val_eq(a -> k, b -> k) THEN
                RETURN false;
            END IF;
        END LOOP;
        RETURN true;
    ELSIF ta = 'array' THEN
        len_a := jsonb_array_length(a);
        len_b := jsonb_array_length(b);
        IF len_a <> len_b THEN
            RETURN false;
        END IF;
        FOR i IN 0 .. len_a - 1 LOOP
            IF NOT chuanshanjia_portable.chuanshanjia_portable_val_eq(a -> i, b -> i) THEN
                RETURN false;
            END IF;
        END LOOP;
        RETURN true;
    ELSE
        RETURN a = b;
    END IF;
END;
$f$;

-- Recursive helper for csj_diff.
CREATE FUNCTION chuanshanjia_portable.chuanshanjia_portable_diff_rec(p text, old_v jsonb, new_v jsonb)
RETURNS TABLE(path text, op text, old_val jsonb, new_val jsonb)
LANGUAGE plpgsql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
DECLARE
    to_t text := jsonb_typeof(old_v);
    tn_t text := jsonb_typeof(new_v);
    k text;
    child text;
    has_o boolean;
    has_n boolean;
    len_o integer;
    len_n integer;
    max_len integer;
    i integer;
BEGIN
    IF chuanshanjia_portable.chuanshanjia_portable_val_eq(old_v, new_v) THEN
        RETURN;
    END IF;

    IF to_t = 'object' AND tn_t = 'object' THEN
        FOR k IN
            SELECT key_name FROM (
                SELECT jsonb_object_keys(old_v) AS key_name
                UNION
                SELECT jsonb_object_keys(new_v) AS key_name
            ) u
            ORDER BY key_name COLLATE "C"
        LOOP
            child := p || '.' || k;
            has_o := old_v ? k;
            has_n := new_v ? k;
            IF has_o AND has_n THEN
                RETURN QUERY SELECT * FROM chuanshanjia_portable.chuanshanjia_portable_diff_rec(child, old_v -> k, new_v -> k);
            ELSIF has_o THEN
                path := child; op := 'removed'; old_val := old_v -> k; new_val := NULL;
                RETURN NEXT;
            ELSE
                path := child; op := 'added'; old_val := NULL; new_val := new_v -> k;
                RETURN NEXT;
            END IF;
        END LOOP;
    ELSIF to_t = 'array' AND tn_t = 'array' THEN
        len_o := jsonb_array_length(old_v);
        len_n := jsonb_array_length(new_v);
        max_len := GREATEST(len_o, len_n);
        FOR i IN 0 .. max_len - 1 LOOP
            child := p || '[' || i::text || ']';
            IF i < len_o AND i < len_n THEN
                RETURN QUERY SELECT * FROM chuanshanjia_portable.chuanshanjia_portable_diff_rec(child, old_v -> i, new_v -> i);
            ELSIF i < len_o THEN
                path := child; op := 'removed'; old_val := old_v -> i; new_val := NULL;
                RETURN NEXT;
            ELSE
                path := child; op := 'added'; old_val := NULL; new_val := new_v -> i;
                RETURN NEXT;
            END IF;
        END LOOP;
    ELSE
        path := p; op := 'changed'; old_val := old_v; new_val := new_v;
        RETURN NEXT;
    END IF;
END;
$f$;

-- Empty-value predicate for csj_strip_empty.
CREATE FUNCTION chuanshanjia_portable.chuanshanjia_portable_is_empty(v jsonb)
RETURNS boolean
LANGUAGE sql
IMMUTABLE PARALLEL SAFE
AS $f$
    SELECT v IS NULL
        OR v = 'null'::jsonb
        OR v = '""'::jsonb
        OR v = '[]'::jsonb
        OR v = '{}'::jsonb;
$f$;

-- Recursive helper for csj_flatten.
CREATE FUNCTION chuanshanjia_portable.chuanshanjia_portable_flatten_rec(prefix text, val jsonb, sep text)
RETURNS TABLE(k text, v jsonb)
LANGUAGE plpgsql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
DECLARE
    ck text;
    cv jsonb;
    next_prefix text;
BEGIN
    IF jsonb_typeof(val) = 'object' AND val <> '{}'::jsonb THEN
        FOR ck, cv IN
            SELECT e.key, e.value
            FROM jsonb_each(val) AS e(key, value)
            ORDER BY e.key COLLATE "C"
        LOOP
            next_prefix := CASE WHEN prefix = '' THEN ck ELSE prefix || sep || ck END;
            RETURN QUERY SELECT * FROM chuanshanjia_portable.chuanshanjia_portable_flatten_rec(next_prefix, cv, sep);
        END LOOP;
    ELSE
        k := prefix;
        v := val;
        RETURN NEXT;
    END IF;
END;
$f$;

-- =========================================================================
-- 1. JSONB Object-Array Statistics (9 public functions)
-- =========================================================================

CREATE FUNCTION chuanshanjia_portable.csj_array_count(doc jsonb, key text)
RETURNS bigint
LANGUAGE sql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
    SELECT CASE
        WHEN jsonb_typeof(doc) <> 'array' THEN NULL::bigint
        ELSE (
            SELECT count(*)::bigint
            FROM jsonb_array_elements(doc) AS elem
            WHERE jsonb_typeof(elem) = 'object'
              AND chuanshanjia_portable.chuanshanjia_portable_to_f64(
                      chuanshanjia_portable.chuanshanjia_portable_find_path(elem, key)
                  ) IS NOT NULL
        )
    END;
$f$;

CREATE FUNCTION chuanshanjia_portable.csj_array_extract_f64(doc jsonb, key text)
RETURNS double precision[]
LANGUAGE sql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
    SELECT CASE
        WHEN jsonb_typeof(doc) <> 'array' THEN NULL::double precision[]
        ELSE COALESCE(
            (
                SELECT array_agg(v ORDER BY ord)
                FROM (
                    SELECT ord,
                           chuanshanjia_portable.chuanshanjia_portable_to_f64(
                               chuanshanjia_portable.chuanshanjia_portable_find_path(elem, key)
                           ) AS v
                    FROM jsonb_array_elements(doc) WITH ORDINALITY AS t(elem, ord)
                    WHERE jsonb_typeof(elem) = 'object'
                ) s
                WHERE v IS NOT NULL
            ),
            '{}'::double precision[]
        )
    END;
$f$;

CREATE FUNCTION chuanshanjia_portable.csj_array_sum(doc jsonb, key text)
RETURNS double precision
LANGUAGE sql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
    SELECT CASE
        WHEN jsonb_typeof(doc) <> 'array' THEN NULL::double precision
        ELSE (
            SELECT sum(v)
            FROM (
                SELECT chuanshanjia_portable.chuanshanjia_portable_to_f64(
                           chuanshanjia_portable.chuanshanjia_portable_find_path(elem, key)
                       ) AS v
                FROM jsonb_array_elements(doc) AS elem
                WHERE jsonb_typeof(elem) = 'object'
            ) s
            WHERE v IS NOT NULL
        )
    END;
$f$;

CREATE FUNCTION chuanshanjia_portable.csj_array_avg(doc jsonb, key text)
RETURNS double precision
LANGUAGE sql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
    SELECT CASE
        WHEN jsonb_typeof(doc) <> 'array' THEN NULL::double precision
        ELSE (
            SELECT avg(v)
            FROM (
                SELECT chuanshanjia_portable.chuanshanjia_portable_to_f64(
                           chuanshanjia_portable.chuanshanjia_portable_find_path(elem, key)
                       ) AS v
                FROM jsonb_array_elements(doc) AS elem
                WHERE jsonb_typeof(elem) = 'object'
            ) s
            WHERE v IS NOT NULL
        )
    END;
$f$;

CREATE FUNCTION chuanshanjia_portable.csj_array_min(doc jsonb, key text)
RETURNS double precision
LANGUAGE sql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
    SELECT CASE
        WHEN jsonb_typeof(doc) <> 'array' THEN NULL::double precision
        ELSE (
            SELECT min(v)
            FROM (
                SELECT chuanshanjia_portable.chuanshanjia_portable_to_f64(
                           chuanshanjia_portable.chuanshanjia_portable_find_path(elem, key)
                       ) AS v
                FROM jsonb_array_elements(doc) AS elem
                WHERE jsonb_typeof(elem) = 'object'
            ) s
            WHERE v IS NOT NULL
        )
    END;
$f$;

CREATE FUNCTION chuanshanjia_portable.csj_array_max(doc jsonb, key text)
RETURNS double precision
LANGUAGE sql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
    SELECT CASE
        WHEN jsonb_typeof(doc) <> 'array' THEN NULL::double precision
        ELSE (
            SELECT max(v)
            FROM (
                SELECT chuanshanjia_portable.chuanshanjia_portable_to_f64(
                           chuanshanjia_portable.chuanshanjia_portable_find_path(elem, key)
                       ) AS v
                FROM jsonb_array_elements(doc) AS elem
                WHERE jsonb_typeof(elem) = 'object'
            ) s
            WHERE v IS NOT NULL
        )
    END;
$f$;

CREATE FUNCTION chuanshanjia_portable.csj_array_stats(doc jsonb, key text)
RETURNS TABLE(
    n bigint,
    sum double precision,
    mean double precision,
    stddev_samp double precision,
    min double precision,
    median double precision,
    max double precision
)
LANGUAGE sql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
    WITH vals AS (
        SELECT chuanshanjia_portable.chuanshanjia_portable_to_f64(
                   chuanshanjia_portable.chuanshanjia_portable_find_path(elem, key)
               ) AS v
        FROM jsonb_array_elements(
            CASE WHEN jsonb_typeof(doc) = 'array' THEN doc ELSE '[]'::jsonb END
        ) AS elem
        WHERE jsonb_typeof(elem) = 'object'
    ),
    clean AS (
        SELECT v FROM vals WHERE v IS NOT NULL
    )
    SELECT
        count(*)::bigint AS n,
        sum(v)::double precision AS sum,
        avg(v)::double precision AS mean,
        stddev_samp(v)::double precision AS stddev_samp,
        min(v)::double precision AS min,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY v)::double precision AS median,
        max(v)::double precision AS max
    FROM clean
    HAVING count(*) > 0;
$f$;

CREATE FUNCTION chuanshanjia_portable.csj_array_weighted_sum(doc jsonb, val_key text, weight_key text)
RETURNS double precision
LANGUAGE sql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
    SELECT CASE
        WHEN jsonb_typeof(doc) <> 'array' THEN NULL::double precision
        ELSE (
            SELECT sum(v * w)
            FROM (
                SELECT chuanshanjia_portable.chuanshanjia_portable_to_f64(
                           chuanshanjia_portable.chuanshanjia_portable_find_path(elem, val_key)
                       ) AS v,
                       chuanshanjia_portable.chuanshanjia_portable_to_f64(
                           chuanshanjia_portable.chuanshanjia_portable_find_path(elem, weight_key)
                       ) AS w
                FROM jsonb_array_elements(doc) AS elem
                WHERE jsonb_typeof(elem) = 'object'
            ) s
            WHERE v IS NOT NULL AND w IS NOT NULL
        )
    END;
$f$;

CREATE FUNCTION chuanshanjia_portable.csj_array_group_sum(doc jsonb, group_key text, val_key text)
RETURNS jsonb
LANGUAGE sql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
    SELECT CASE
        WHEN jsonb_typeof(doc) <> 'array' THEN NULL::jsonb
        ELSE COALESCE(
            (
                SELECT jsonb_object_agg(g, to_jsonb(s))
                FROM (
                    SELECT g, sum(v) AS s
                    FROM (
                        SELECT chuanshanjia_portable.chuanshanjia_portable_to_group_str(
                                   chuanshanjia_portable.chuanshanjia_portable_find_path(elem, group_key)
                               ) AS g,
                               chuanshanjia_portable.chuanshanjia_portable_to_f64(
                                   chuanshanjia_portable.chuanshanjia_portable_find_path(elem, val_key)
                               ) AS v
                        FROM jsonb_array_elements(doc) AS elem
                        WHERE jsonb_typeof(elem) = 'object'
                    ) pairs
                    WHERE g IS NOT NULL AND v IS NOT NULL
                    GROUP BY g
                ) grouped
                WHERE s IS NOT NULL
                  AND s <> 'NaN'::double precision
                  AND s <> 'Infinity'::double precision
                  AND s <> '-Infinity'::double precision
            ),
            '{}'::jsonb
        )
    END;
$f$;

-- =========================================================================
-- 2. Recursive JSONB Diff & Change Audit (3 public functions)
-- =========================================================================

CREATE FUNCTION chuanshanjia_portable.csj_diff(old_doc jsonb, new_doc jsonb)
RETURNS TABLE(path text, op text, old_val jsonb, new_val jsonb)
LANGUAGE sql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
    SELECT * FROM chuanshanjia_portable.chuanshanjia_portable_diff_rec('$', old_doc, new_doc);
$f$;

CREATE FUNCTION chuanshanjia_portable.csj_diff_summary(old_doc jsonb, new_doc jsonb)
RETURNS TABLE(added bigint, removed bigint, changed bigint, total_diffs bigint, is_equal boolean)
LANGUAGE sql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
    WITH d AS (
        SELECT op FROM chuanshanjia_portable.csj_diff(old_doc, new_doc)
    ),
    c AS (
        SELECT
            count(*) FILTER (WHERE op = 'added')::bigint AS added,
            count(*) FILTER (WHERE op = 'removed')::bigint AS removed,
            count(*) FILTER (WHERE op = 'changed')::bigint AS changed
        FROM d
    )
    SELECT
        added,
        removed,
        changed,
        (added + removed + changed)::bigint AS total_diffs,
        (added + removed + changed = 0) AS is_equal
    FROM c;
$f$;

CREATE FUNCTION chuanshanjia_portable.csj_changed_keys(old_doc jsonb, new_doc jsonb)
RETURNS text[]
LANGUAGE sql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
    SELECT CASE
        WHEN jsonb_typeof(old_doc) <> 'object' OR jsonb_typeof(new_doc) <> 'object'
            THEN '{}'::text[]
        ELSE COALESCE(
            (
                SELECT array_agg(k ORDER BY k COLLATE "C")
                FROM (
                    SELECT jsonb_object_keys(old_doc) AS k
                    UNION
                    SELECT jsonb_object_keys(new_doc) AS k
                ) u
                WHERE NOT (old_doc ? k AND new_doc ? k)
                   OR NOT chuanshanjia_portable.chuanshanjia_portable_val_eq(old_doc -> k, new_doc -> k)
            ),
            '{}'::text[]
        )
    END;
$f$;

-- =========================================================================
-- 3. Deep Merge & Sanitization (5 public functions)
-- =========================================================================

CREATE FUNCTION chuanshanjia_portable.csj_deep_merge(base jsonb, patch jsonb)
RETURNS jsonb
LANGUAGE sql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
    SELECT CASE
        WHEN jsonb_typeof(base) = 'object' AND jsonb_typeof(patch) = 'object' THEN
            COALESCE(
                (
                    SELECT jsonb_object_agg(
                        k,
                        CASE
                            WHEN base ? k AND patch ? k THEN
                                chuanshanjia_portable.csj_deep_merge(base -> k, patch -> k)
                            WHEN patch ? k THEN
                                patch -> k
                            ELSE
                                base -> k
                        END
                    )
                    FROM (
                        SELECT jsonb_object_keys(base) AS k
                        UNION
                        SELECT jsonb_object_keys(patch) AS k
                    ) u
                ),
                '{}'::jsonb
            )
        ELSE patch
    END;
$f$;

CREATE FUNCTION chuanshanjia_portable.csj_strip_nulls_deep(doc jsonb, strip_array_nulls boolean DEFAULT true)
RETURNS jsonb
LANGUAGE sql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
    SELECT CASE
        WHEN jsonb_typeof(doc) = 'object' THEN
            COALESCE(
                (
                    SELECT jsonb_object_agg(
                        e.key,
                        chuanshanjia_portable.csj_strip_nulls_deep(e.value, strip_array_nulls)
                    )
                    FROM jsonb_each(doc) AS e(key, value)
                    WHERE jsonb_typeof(e.value) <> 'null'
                ),
                '{}'::jsonb
            )
        WHEN jsonb_typeof(doc) = 'array' THEN
            COALESCE(
                (
                    SELECT jsonb_agg(
                        chuanshanjia_portable.csj_strip_nulls_deep(e.value, strip_array_nulls)
                        ORDER BY e.ord
                    )
                    FROM jsonb_array_elements(doc) WITH ORDINALITY AS e(value, ord)
                    WHERE NOT (strip_array_nulls AND jsonb_typeof(e.value) = 'null')
                ),
                '[]'::jsonb
            )
        ELSE doc
    END;
$f$;

CREATE FUNCTION chuanshanjia_portable.csj_strip_empty(doc jsonb)
RETURNS jsonb
LANGUAGE sql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
    SELECT CASE
        WHEN jsonb_typeof(doc) = 'object' THEN
            COALESCE(
                (
                    SELECT jsonb_object_agg(key, cleaned)
                    FROM (
                        SELECT e.key, chuanshanjia_portable.csj_strip_empty(e.value) AS cleaned
                        FROM jsonb_each(doc) AS e(key, value)
                    ) s
                    WHERE NOT chuanshanjia_portable.chuanshanjia_portable_is_empty(cleaned)
                ),
                '{}'::jsonb
            )
        WHEN jsonb_typeof(doc) = 'array' THEN
            COALESCE(
                (
                    SELECT jsonb_agg(cleaned ORDER BY ord)
                    FROM (
                        SELECT e.ord, chuanshanjia_portable.csj_strip_empty(e.value) AS cleaned
                        FROM jsonb_array_elements(doc) WITH ORDINALITY AS e(value, ord)
                    ) s
                    WHERE NOT chuanshanjia_portable.chuanshanjia_portable_is_empty(cleaned)
                ),
                '[]'::jsonb
            )
        ELSE doc
    END;
$f$;

CREATE FUNCTION chuanshanjia_portable.csj_pick(doc jsonb, keys text[])
RETURNS jsonb
LANGUAGE plpgsql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
BEGIN
    IF EXISTS (SELECT 1 FROM unnest(keys) AS u(k) WHERE u.k IS NULL) THEN
        RAISE EXCEPTION 'array contains NULL' USING ERRCODE = 'null_value_not_allowed';
    END IF;
    IF jsonb_typeof(doc) <> 'object' THEN
        RETURN doc;
    END IF;
    RETURN COALESCE(
        (
            SELECT jsonb_object_agg(e.key, e.value)
            FROM jsonb_each(doc) AS e(key, value)
            WHERE e.key = ANY(keys)
        ),
        '{}'::jsonb
    );
END;
$f$;

CREATE FUNCTION chuanshanjia_portable.csj_omit(doc jsonb, keys text[])
RETURNS jsonb
LANGUAGE plpgsql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
BEGIN
    IF EXISTS (SELECT 1 FROM unnest(keys) AS u(k) WHERE u.k IS NULL) THEN
        RAISE EXCEPTION 'array contains NULL' USING ERRCODE = 'null_value_not_allowed';
    END IF;
    IF jsonb_typeof(doc) <> 'object' THEN
        RETURN doc;
    END IF;
    RETURN COALESCE(
        (
            SELECT jsonb_object_agg(e.key, e.value)
            FROM jsonb_each(doc) AS e(key, value)
            WHERE NOT (e.key = ANY(keys))
        ),
        '{}'::jsonb
    );
END;
$f$;

-- =========================================================================
-- 4. Flatten & Schema Depth Inspection (2 public functions)
-- =========================================================================

CREATE FUNCTION chuanshanjia_portable.csj_flatten(doc jsonb, sep text DEFAULT '.')
RETURNS jsonb
LANGUAGE plpgsql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
DECLARE
    out_obj jsonb := '{}'::jsonb;
    rec record;
BEGIN
    IF jsonb_typeof(doc) <> 'object' THEN
        RETURN doc;
    END IF;
    FOR rec IN SELECT k, v FROM chuanshanjia_portable.chuanshanjia_portable_flatten_rec('', doc, sep) LOOP
        out_obj := out_obj || jsonb_build_object(rec.k, rec.v);
    END LOOP;
    RETURN out_obj;
END;
$f$;

CREATE FUNCTION chuanshanjia_portable.csj_max_depth(doc jsonb)
RETURNS integer
LANGUAGE sql
IMMUTABLE STRICT PARALLEL SAFE
AS $f$
    SELECT CASE
        WHEN jsonb_typeof(doc) = 'object' THEN
            CASE WHEN doc = '{}'::jsonb THEN 1
                 ELSE 1 + COALESCE((SELECT max(chuanshanjia_portable.csj_max_depth(e.value)) FROM jsonb_each(doc) AS e(key, value)), 0)
            END
        WHEN jsonb_typeof(doc) = 'array' THEN
            CASE WHEN doc = '[]'::jsonb THEN 1
                 ELSE 1 + COALESCE((SELECT max(chuanshanjia_portable.csj_max_depth(e.value)) FROM jsonb_array_elements(doc) AS e(value)), 0)
            END
        ELSE 0
    END;
$f$;

COMMIT;
