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

const view = document.getElementById("view");
async function route() {
  statusLine.textContent = "";
  const match = location.hash.match(/^#\/recipes\/(\d+)$/);
  try {
    if (match) {
      try {
        const recipe = await call("GET", "/api/recipes/" + match[1]);
        const list = el("ul");
        list.append(...recipe.ingredients.map((item) => el("li", item)));
        const back = el("a", "Back to recipes");
        back.href = "#/";
        view.replaceChildren(el("h2", recipe.name), list, back);
      } catch (error) {
        if (error.status !== 404) throw error;
        const back = el("a", "Back to recipes");
        back.href = "#/";
        view.replaceChildren(el("p", "Recipe not found"), back);
      }
      return;
    }
    const recipes = await call("GET", "/api/recipes");
    const list = el("ul");
    for (const recipe of recipes) {
      const link = el("a", recipe.name);
      link.href = "#/recipes/" + recipe.id;
      const item = el("li");
      item.append(link);
      list.append(item);
    }
    view.replaceChildren(recipes.length ? list : el("p", "No recipes yet"));
  } catch (error) { show(error); }
}
window.addEventListener("hashchange", route);
route();
