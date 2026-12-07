# API y HEADERS como en el paso 1
r = requests.post(f"{API}/v1/messages", headers=HEADERS, json={
    "linea": "1234567890",
    "para": "56987654321",
    "tipo": "texto",
    "texto": "¡Hola Carolina! Sí, tenemos 3 modelos.",
})
print(r.json())
