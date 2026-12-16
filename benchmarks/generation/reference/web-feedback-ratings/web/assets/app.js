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

async function stats() {
  const result = await call("GET", "/api/feedback/stats");
  document.getElementById("average").textContent = result.average === null ? "No ratings yet" : "Average rating: " + result.average.toFixed(1);
}
document.getElementById("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await call("POST", "/api/feedback", {rating: Number(document.getElementById("rating").value), comment: document.getElementById("comment").value});
    statusLine.textContent = "Thank you";
    await stats();
  } catch (error) { show(error); }
});
stats().catch(show);
