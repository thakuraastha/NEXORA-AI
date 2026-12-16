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

const list = document.getElementById("expenses");
async function load() {
  const [expenses, summary] = await Promise.all([call("GET", "/api/expenses"), call("GET", "/api/expenses/summary")]);
  document.getElementById("total").textContent = "Total: " + summary.total.toFixed(2);
  list.replaceChildren(...expenses.map((expense) => {
    const item = el("li", expense.description + " " + expense.amount.toFixed(2) + " ");
    const remove = el("button", "Delete");
    remove.type = "button";
    remove.addEventListener("click", () => call("DELETE", "/api/expenses/" + expense.id).then(load).catch(show));
    item.append(remove);
    return item;
  }));
}
document.getElementById("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await call("POST", "/api/expenses", {description: document.getElementById("description").value, amount: Number(document.getElementById("amount").value)});
    statusLine.textContent = "";
    await load();
  } catch (error) { show(error); }
});
load().catch(show);
