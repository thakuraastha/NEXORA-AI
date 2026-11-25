"use strict";
const form = document.getElementById("greeting-form");
const output = document.getElementById("greeting");
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = form.querySelector("button");
  button.disabled = true;
  output.textContent = "Asking the API…";
  try {
    const response = await fetch("/api/greet", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({name: document.getElementById("name").value.trim() || "developer"})
    });
    if (!response.ok) throw new Error("The API could not return a greeting.");
    const data = await response.json();
    output.textContent = data.message;
  } catch (error) {
    output.textContent = error.message || "The API is unavailable. Try again.";
  } finally {
    button.disabled = false;
  }
});
