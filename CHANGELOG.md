# Changelog

## 0.1.0 — 2026-12-18

- 首次發布：`chuanshanjia` 0.1.0（commit `9e26b78`）的純 SQL / PL/pgSQL 可攜版，19 個公開函式同名、同簽章、同預設值、同屬性（`IMMUTABLE STRICT PARALLEL SAFE`）。
- 三種安裝方式：`install_plain.sql`、檔案系統 `CREATE EXTENSION`、`pg_tle`。
- 3-way 獨立 Python 參考實作 vs Rust `chuanshanjia` 0.1.0 vs `chuanshanjia_portable` 0.1.0 對照驗證全數通過。
- PostgreSQL 14–19 × 三種安裝方式（18 組合）本機與 GitHub Actions CI 全數通過。
