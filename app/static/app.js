// Streams a disclosure draft from the API (server-sent events over a POST request).
async function streamDraft(button) {
  const target = document.getElementById(button.dataset.target);
  const meta = document.getElementById(button.dataset.target + "-meta");
  button.disabled = true;
  button.setAttribute("aria-busy", "true");
  target.textContent = "";
  meta.textContent = "";
  target.classList.add("streaming");
  try {
    const response = await fetch(button.dataset.url, { method: "POST", headers: { Accept: "text/event-stream" } });
    if (!response.ok) {
      const error = await response.json().catch(() => ({ detail: response.statusText }));
      meta.textContent = error.detail;
      meta.classList.add("error");
      return;
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let end;
      while ((end = buffer.indexOf("\n\n")) >= 0) {
        const block = buffer.slice(0, end);
        buffer = buffer.slice(end + 2);
        const data = block.split("\n").filter((l) => l.startsWith("data: ")).map((l) => l.slice(6)).join("\n");
        if (data) handle(JSON.parse(data), target, meta);
      }
    }
  } catch (err) {
    meta.textContent = "The connection was interrupted: " + err;
  } finally {
    button.disabled = false;
    button.removeAttribute("aria-busy");
    target.classList.remove("streaming");
  }
}

function handle(message, target, meta) {
  if (message.type === "token") {
    target.textContent += message.text;
  } else if (message.type === "done") {
    const notes = [];
    if (message.cached) notes.push("Same data as last time: replayed from the cache, no credit used.");
    if (message.unverified && message.unverified.length) {
      notes.push("Check these numbers, they are not in your data: " + message.unverified.join(", "));
    }
    meta.textContent = notes.join(" ");
  } else if (message.type === "error") {
    meta.textContent = message.message;
    meta.classList.add("error");
  }
}

// Copies the calculator's totals into the B3 form. The user still has to save.
function useCalculated(button) {
  const card = button.closest("article");
  for (const { name, value } of button.attributes) {
    if (!name.startsWith("data-field-")) continue;
    const input = card.querySelector(`input[name="${name.slice("data-field-".length)}"]`);
    if (input) input.value = value;
  }
}
