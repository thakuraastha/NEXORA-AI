"use strict";
async function call(method, path, body) {
  const response = await fetch(path, {method, headers: {"Content-Type": "application/json"}, body: body === undefined ? undefined : JSON.stringify(body)});
  const data = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) {
    const error = new Error("Error " + response.status + ": " + (data && typeof data.detail === "string" ? data.detail : "invalid input"));
    error.status = response.status;
    throw error;
  }
  return data;
}
function el(tag, text) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}
const statusLine = document.getElementById("status");
function show(error) { statusLine.textContent = error.message; }

const list = document.getElementById("items");
async function load() {
  const items = await call("GET", "/api/items");
  statusLine.textContent = items.length ? "" : "Your list is empty";
  list.replaceChildren(...items.map((item) => {
    const row = el("li", item.name + " x" + item.quantity + " ");
    const label = el("label");
    const box = el("input");
    box.type = "checkbox";
    box.checked = item.purchased;
    box.addEventListener("change", () => call("PATCH", "/api/items/" + item.id, {purchased: box.checked}).then(load).catch(show));
    label.append(box, " Purchased");
    row.append(label);
    return row;
  }));
}
document.getElementById("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await call("POST", "/api/items", {name: document.getElementById("item").value, quantity: Number(document.getElementById("quantity").value)});
    await load();
  } catch (error) { show(error); }
});
document.getElementById("clear").addEventListener("click", () => call("POST", "/api/items/clear-purchased").then(load).catch(show));
load().catch(show);
