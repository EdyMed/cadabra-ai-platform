// API y HEADERS como en el paso 1
const registro = await fetch(`${API}/v1/webhook`, {
  method: "PUT",
  headers: HEADERS,
  body: JSON.stringify({ url: "https://tu-n8n.com/webhook/cadabra-clientes" }),
});
console.log(await registro.json()); // trae tu secreto de firma (whsec_…): guárdalo
