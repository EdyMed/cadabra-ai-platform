#!/usr/bin/env bash
# Prueba de conexión con la API de Cadabra.
# Uso: CADABRA_API_KEY=cbr_test_... LINEA=<phone_number_id> PARA=569XXXXXXXX ./curl.sh
API="https://plataforma.appcadabra.cl"

# 1) ¿Funciona mi llave?  → {"ok": true, "empresa": ..., "lineas": [...]}
curl -s "$API/v1/ping" -H "Authorization: Bearer $CADABRA_API_KEY"
echo

# 2) Enviar un texto (el cliente debe haberte escrito en las últimas 24 h)
curl -s -X POST "$API/v1/messages" \
  -H "Authorization: Bearer $CADABRA_API_KEY" \
  -H "Content-Type: application/json" \
  -d "{\"linea\": \"$LINEA\", \"para\": \"$PARA\", \"tipo\": \"texto\", \"texto\": \"Hola desde mi sistema 👋\"}"
echo
