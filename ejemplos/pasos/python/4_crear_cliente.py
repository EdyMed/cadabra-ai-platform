# API y HEADERS como en el paso 1
r = requests.post(f"{API}/v1/clientes", headers=HEADERS,
                  json={"nombre": "Ferretería Los Andes", "id_externo": "crm-00042"})
cliente = r.json()["cliente"]
print(cliente["id"], cliente["estado"])
