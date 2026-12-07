# API y HEADERS como en el paso 1
r = requests.post(f"{API}/v1/clientes/{cliente['id']}/enlace", headers=HEADERS)
print(r.json()["url"])   # envíaselo a tu cliente
