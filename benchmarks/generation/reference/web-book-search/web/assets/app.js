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

const results = document.getElementById("results");
document.getElementById("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const books = await call("GET", "/api/books?" + new URLSearchParams({q: document.getElementById("q").value}));
    results.replaceChildren(...books.map((book) => el("li", book.title + " by " + book.author)));
    statusLine.textContent = books.length ? "" : "No books found";
  } catch (error) { show(error); }
});
