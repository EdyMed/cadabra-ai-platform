import crypto from "node:crypto";

// cuerpo: el texto EXACTO que llegó (sin re-armar el JSON)
function esDeCadabra(secreto, cuerpo, ts, firma) {
  const esperada = "sha256=" + crypto.createHmac("sha256", secreto).update(`${ts}.${cuerpo}`).digest("hex");
  const a = Buffer.from(esperada), b = Buffer.from(firma || "");
  return a.length === b.length && crypto.timingSafeEqual(a, b) && Math.abs(Date.now() / 1000 - Number(ts)) < 300;
}
