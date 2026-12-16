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

document.getElementById("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const value = (id) => document.getElementById(id).value;
  try {
    await call("POST", "/api/messages", {name: value("name"), email: value("email"), message: value("message")});
    statusLine.textContent = "Message sent";
  } catch (error) { show(error); }
});
