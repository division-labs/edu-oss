#!/usr/bin/env bash
set -euo pipefail

# Generate internal CA and server TLS keypair for EduOSS internal mTLS / DB TLS (#20, #141).
OUT_DIR="${1:-deploy/tls/certs}"
CERT_ALG="${EDUOSS_TLS_CERT_ALG:-ecdsa}"
mkdir -p "$OUT_DIR"

if [[ -f "$OUT_DIR/server.crt" && -f "$OUT_DIR/server.key" && -f "$OUT_DIR/ca.crt" ]]; then
  echo "Internal TLS certificates already present in $OUT_DIR"
  exit 0
fi

if [[ "$CERT_ALG" == "ecdsa" ]]; then
  openssl ecparam -name secp384r1 -genkey -noout -out "$OUT_DIR/ca.key"
  openssl req -x509 -new -key "$OUT_DIR/ca.key" -sha384 -days 825 -out "$OUT_DIR/ca.crt" \
    -subj "/CN=eduoss-internal-ca"
  openssl ecparam -name secp384r1 -genkey -noout -out "$OUT_DIR/server.key"
  openssl req -new -key "$OUT_DIR/server.key" -sha384 -out "$OUT_DIR/server.csr" \
    -subj "/CN=eduoss-internal"
else
  openssl req -x509 -nodes -newkey rsa:4096 -days 825 \
    -keyout "$OUT_DIR/ca.key" -out "$OUT_DIR/ca.crt" \
    -subj "/CN=eduoss-internal-ca"
  openssl req -nodes -newkey rsa:2048 \
    -keyout "$OUT_DIR/server.key" -out "$OUT_DIR/server.csr" \
    -subj "/CN=eduoss-internal"
fi

cat > "$OUT_DIR/san.ext" <<'EOF'
subjectAltName=DNS:sis-postgres,DNS:sis-pgbouncer,DNS:minio,DNS:eduai,DNS:superset,DNS:openmetadata-server,DNS:mlflow,DNS:dagster-webserver,DNS:frappe-frontend,DNS:localhost,IP:127.0.0.1
extendedKeyUsage=serverAuth,clientAuth
EOF

openssl x509 -req -in "$OUT_DIR/server.csr" -CA "$OUT_DIR/ca.crt" -CAkey "$OUT_DIR/ca.key" \
  -CAcreateserial -out "$OUT_DIR/server.crt" -days 365 -extfile "$OUT_DIR/san.ext"

chmod 600 "$OUT_DIR/ca.key" "$OUT_DIR/server.key"
chmod 644 "$OUT_DIR/ca.crt" "$OUT_DIR/server.crt"
rm -f "$OUT_DIR/server.csr" "$OUT_DIR/san.ext"
echo "Generated internal TLS certificates ($CERT_ALG) in $OUT_DIR"
