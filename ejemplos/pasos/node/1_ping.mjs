// Antes, en la terminal: export CADABRA_API_KEY="cbr_live_…"
// Node 18 o superior (guárdalo como .mjs)
const API = "https://plataforma.appcadabra.cl";
const HEADERS = {
  Authorization: `Bearer ${process.env.CADABRA_API_KEY}`,
  "Content-Type": "application/json",
};

const ping = await fetch(`${API}/v1/ping`, { headers: HEADERS });
console.log(await ping.json());
