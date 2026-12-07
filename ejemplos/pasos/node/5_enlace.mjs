// API y HEADERS como en el paso 1
const enlace = await fetch(`${API}/v1/clientes/${cliente.id}/enlace`, { method: "POST", headers: HEADERS });
console.log((await enlace.json()).url); // envíaselo a tu cliente
