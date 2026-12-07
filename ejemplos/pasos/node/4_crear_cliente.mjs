// API y HEADERS como en el paso 1
const alta = await fetch(`${API}/v1/clientes`, {
  method: "POST",
  headers: HEADERS,
  body: JSON.stringify({ nombre: "Ferretería Los Andes", id_externo: "crm-00042" }),
});
const { cliente } = await alta.json();
console.log(cliente.id, cliente.estado);
