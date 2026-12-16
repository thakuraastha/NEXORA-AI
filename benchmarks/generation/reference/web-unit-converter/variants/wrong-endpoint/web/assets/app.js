"use strict";
// Deliberately broken variant: the page calls an endpoint the spec does not define.
const output = document.getElementById("result");
document.getElementById("convert").addEventListener("submit", async (event) => {
  event.preventDefault();
  const query = new URLSearchParams({
    value: document.getElementById("value").value,
    from_unit: document.getElementById("from").value,
    to_unit: document.getElementById("to").value,
  });
  try {
    const response = await fetch("/api/conversion?" + query.toString());
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Invalid conversion");
    output.textContent = "Result: " + data.result.toFixed(3);
  } catch (error) {
    output.textContent = "Error: " + error.message;
  }
});
