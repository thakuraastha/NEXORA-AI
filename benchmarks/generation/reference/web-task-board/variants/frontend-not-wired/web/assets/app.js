"use strict";
// Deliberately broken variant: the page keeps tasks in local state and never calls the API.
const list = document.getElementById("tasks");
const status = document.getElementById("status");
const tasks = [];
let nextId = 1;

function render() {
  list.replaceChildren();
  status.textContent = tasks.length ? "" : "No tasks yet";
  for (const task of tasks) {
    const item = document.createElement("li");
    const label = document.createElement("label");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = task.done;
    box.addEventListener("change", () => { task.done = box.checked; render(); });
    label.append(box, " Done ");
    const title = document.createElement("span");
    title.textContent = task.title;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "Delete";
    remove.addEventListener("click", () => { tasks.splice(tasks.indexOf(task), 1); render(); });
    item.append(title, label, remove);
    list.append(item);
  }
}

document.getElementById("add").addEventListener("submit", (event) => {
  event.preventDefault();
  const field = document.getElementById("title");
  tasks.push({id: nextId++, title: field.value.trim(), done: false});
  field.value = "";
  render();
});
render();
