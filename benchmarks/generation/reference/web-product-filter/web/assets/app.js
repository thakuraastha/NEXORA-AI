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

const select = document.getElementById("category");
const list = document.getElementById("products");
async function load() {
  const query = select.value ? "?" + new URLSearchParams({category: select.value}) : "";
  try {
    const products = await call("GET", "/api/products" + query);
    list.replaceChildren(...products.map((product) => el("li", product.name + " (" + product.category + ")")));
    statusLine.textContent = products.length ? "" : "No products in this category";
  } catch (error) { show(error); }
}
select.addEventListener("change", load);
load();
