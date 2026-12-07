# API y HEADERS como en el paso 1
r = requests.put(f"{API}/v1/webhook", headers=HEADERS,
                 json={"url": "https://tu-n8n.com/webhook/cadabra-clientes"})
print(r.json())   # trae tu secreto de firma (whsec_…): guárdalo
