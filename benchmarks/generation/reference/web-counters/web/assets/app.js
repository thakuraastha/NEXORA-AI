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

const list = document.getElementById("counters");
function row(counter) {
  const item = el("li", counter.name + ": ");
  const value = el("span", String(counter.value));
  const up = el("button", "Increment");
  const down = el("button", "Decrement");
  for (const [button, action] of [[up, "increment"], [down, "decrement"]]) {
    button.type = "button";
    button.addEventListener("click", async () => {
      try {
        const result = await call("POST", "/api/counters/" + encodeURIComponent(counter.name) + "/" + action);
        value.textContent = String(result.value);
      } catch (error) { show(error); }
    });
  }
  item.append(value, " ", up, " ", down);
  return item;
}
async function load() { list.replaceChildren(...(await call("GET", "/api/counters")).map(row)); }
document.getElementById("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await call("POST", "/api/counters", {name: document.getElementById("name").value});
    await load();
  } catch (error) { show(error); }
});
load().catch(show);
