// API y HEADERS como en el paso 1
const envio = await fetch(`${API}/v1/messages`, {
  method: "POST",
  headers: HEADERS,
  body: JSON.stringify({
    linea: "1234567890",
    para: "56987654321",
    tipo: "texto",
    texto: "¡Hola Carolina! Sí, tenemos 3 modelos.",
  }),
});
console.log(await envio.json());
