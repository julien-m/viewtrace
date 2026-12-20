const form = document.querySelector("form");
const field = document.querySelector("#folder");
const submit = form.querySelector("button");
const status = document.querySelector("#status");
const review = document.querySelector("#review");
const help = document.querySelector("#help");

field.addEventListener("input", () => {
  submit.disabled = !field.value.trim();
  document.body.dataset.state = submit.disabled ? "empty" : "ready";
});

review.addEventListener("click", () => {
  help.hidden = !help.hidden;
  review.setAttribute("aria-expanded", String(!help.hidden));
  document.body.dataset.state = help.hidden ? "empty" : "details";
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (submit.disabled || !field.value.trim()) return;
  submit.disabled = true;
  status.textContent = "Submitting…";
  document.body.dataset.state = "submitting";
  try {
    const response = await fetch("/api/folders", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ folder: field.value }),
    });
    if (!response.ok) throw new Error("Folder rejected");
    history.replaceState({}, "", "/confirmation");
    status.textContent = "Folder submitted.";
    document.body.dataset.state = "confirmation";
  } catch {
    submit.disabled = false;
    status.textContent = "Could not submit the folder.";
    document.body.dataset.state = "error";
  }
});

document.body.dataset.state = "empty";
