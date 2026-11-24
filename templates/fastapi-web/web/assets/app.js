"use strict";
document.getElementById("greeting-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const name = document.getElementById("name").value.trim() || "developer";
  document.getElementById("greeting").textContent = `Hello, ${name}!`;
});
