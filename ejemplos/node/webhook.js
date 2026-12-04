// Bot mínimo en Node.js (18+): recibe los mensajes de Cadabra, verifica la firma y responde por la API.
//   npm install express
//   CADABRA_API_KEY=cbr_live_... CADABRA_SECRETO=whsec_... node webhook.js
const crypto = require("crypto");
const express = require("express");

const API = "https://plataforma.appcadabra.cl";
const { CADABRA_API_KEY, CADABRA_SECRETO } = process.env;
const app = express();

function firmaValida(cuerpo, timestamp, firma) {
  if (!timestamp || Math.abs(Date.now() / 1000 - Number(timestamp)) > 300) return false;
  const esperada = "sha256=" + crypto.createHmac("sha256", CADABRA_SECRETO)
    .update(`${timestamp}.`).update(cuerpo).digest("hex");
  const a = Buffer.from(esperada), b = Buffer.from(firma || "");
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

// express.raw: la firma se calcula sobre el cuerpo EXACTO que llegó, no sobre el JSON re-armado.
app.post("/cadabra", express.raw({ type: "application/json" }), async (req, res) => {
  if (!firmaValida(req.body, req.get("X-Cadabra-Timestamp"), req.get("X-Cadabra-Firma"))) {
    return res.sendStatus(401);
  }
  res.sendStatus(200); // responde rápido: Cadabra reintenta si no recibe un 2xx en 10 s
  const evento = JSON.parse(req.body);
  if (evento.evento !== "mensaje.recibido" || evento.prueba) return;
  await fetch(`${API}/v1/messages`, {
    method: "POST",
    headers: { Authorization: `Bearer ${CADABRA_API_KEY}`, "Content-Type": "application/json" },
    body: JSON.stringify({
      linea: evento.linea.phone_number_id,
      para: evento.contacto.telefono,
      tipo: "texto",
      texto: `Recibí tu mensaje: ${evento.mensaje.texto}`,
    }),
  });
});

app.listen(8000, () => console.log("Escuchando en http://localhost:8000/cadabra"));
