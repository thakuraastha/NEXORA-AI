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

const select = document.getElementById("event");
async function load() {
  const events = await call("GET", "/api/events");
  select.replaceChildren(...events.map((item) => {
    const option = el("option", item.title);
    option.value = String(item.id);
    return option;
  }));
}
document.getElementById("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const result = await call("POST", "/api/events/" + select.value + "/rsvps", {name: document.getElementById("name").value});
    statusLine.textContent = "You're registered: " + result.remaining + " places left";
  } catch (error) {
    statusLine.textContent = error.status === 409 ? "Sorry, this event is full" : error.message;
  }
});
load().catch(show);
