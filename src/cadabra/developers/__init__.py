"""Developers: líneas que responde el sistema del developer (motor 'webhook'), API keys y webhooks salientes.

Plan: docs/plan-developers.md. Flujo:
  Meta → gateway → worker (conversations/entrada.py) → evento simple (eventos.py) → cola de webhooks
  → entregas.py firma (firma.py) y hace POST al sistema del developer, con reintentos
  El developer responde con POST /v1/messages (api.py), autenticado con su API key (llaves.py).
"""
