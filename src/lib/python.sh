#!/usr/bin/env bash
# ── Python-генератор ─────────────────────────────────────────────────────
py() { RP_CONF=$CONF RP_CLIENTS=$CLIENTS RP_ETC=$ETC python3 -I "$RP_PY" "$@"; }

py_install() {
  mkdir -p "$LIB" &&
    py_source >"$LIB/rp.py.new" && chmod 644 "$LIB/rp.py.new" && mv -T -- "$LIB/rp.py.new" "$LIB/rp.py" &&
    client_hy2_source >"$LIB/client_hy2.py.new" && chmod 644 "$LIB/client_hy2.py.new" &&
    mv -T -- "$LIB/client_hy2.py.new" "$LIB/client_hy2.py"
}
