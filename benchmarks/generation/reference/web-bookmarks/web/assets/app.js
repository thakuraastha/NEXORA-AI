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

const list = document.getElementById("bookmarks");
async function load() {
  const tag = document.getElementById("filter-tag").value.trim();
  const bookmarks = await call("GET", "/api/bookmarks" + (tag ? "?" + new URLSearchParams({tag}) : ""));
  list.replaceChildren(...bookmarks.map((bookmark) => {
    const item = el("li");
    const link = el("a", bookmark.title);
    link.href = bookmark.url;
    link.rel = "noopener noreferrer";
    const remove = el("button", "Delete");
    remove.type = "button";
    remove.addEventListener("click", () => call("DELETE", "/api/bookmarks/" + bookmark.id).then(load).catch(show));
    item.append(link, " [" + bookmark.tag + "] ", remove);
    return item;
  }));
}
document.getElementById("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const value = (id) => document.getElementById(id).value;
  try {
    await call("POST", "/api/bookmarks", {url: value("url"), title: value("title"), tag: value("tag")});
    statusLine.textContent = "";
    await load();
  } catch (error) { show(error); }
});
document.getElementById("filter").addEventListener("submit", (event) => { event.preventDefault(); load().catch(show); });
load().catch(show);
