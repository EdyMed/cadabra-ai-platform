# Antes, en la terminal: export CADABRA_API_KEY="cbr_live_…"
import os
import requests

API = "https://plataforma.appcadabra.cl"
HEADERS = {"Authorization": f"Bearer {os.environ['CADABRA_API_KEY']}"}

print(requests.get(f"{API}/v1/ping", headers=HEADERS).json())
