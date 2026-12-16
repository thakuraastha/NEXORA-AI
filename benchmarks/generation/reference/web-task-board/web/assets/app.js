"use strict";
const list = document.getElementById("tasks");
const status = document.getElementById("status");

async function call(method, path, body) {
  const response = await fetch(path, {method, headers: {"Content-Type": "application/json"}, body: body ? JSON.stringify(body) : undefined});
  if (!response.ok) throw new Error("Request failed (" + response.status + ")");
  return response.status === 204 ? null : response.json();
}

function render(tasks) {
  list.replaceChildren();
  status.textContent = tasks.length ? "" : "No tasks yet";
  for (const task of tasks) {
    const item = document.createElement("li");
    const label = document.createElement("label");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = task.done;
    box.addEventListener("change", () => call("PATCH", "/api/tasks/" + task.id, {done: box.checked}).then(load).catch(show));
    label.append(box, " Done ");
    const title = document.createElement("span");
    title.textContent = task.title;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "Delete";
    remove.addEventListener("click", () => call("DELETE", "/api/tasks/" + task.id).then(load).catch(show));
    item.append(title, label, remove);
    list.append(item);
  }
}

function show(error) { status.textContent = error.message; }
function load() { return call("GET", "/api/tasks").then(render).catch(show); }

document.getElementById("add").addEventListener("submit", async (event) => {
  event.preventDefault();
  const field = document.getElementById("title");
  try {
    await call("POST", "/api/tasks", {title: field.value});
    field.value = "";
    await load();
  } catch (error) { show(error); }
});
load();
