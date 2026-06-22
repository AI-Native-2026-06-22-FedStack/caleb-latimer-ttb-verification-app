const healthOutput = document.querySelector("#health-output");

async function loadHealth() {
  try {
    const response = await fetch("/health", { headers: { Accept: "application/json" } });

    if (!response.ok) {
      throw new Error(`Health check failed with ${response.status}`);
    }

    const data = await response.json();
    healthOutput.textContent = JSON.stringify(data, null, 2);
    healthOutput.dataset.state = "ok";
  } catch (error) {
    healthOutput.textContent = error instanceof Error ? error.message : "Health check failed";
    healthOutput.dataset.state = "error";
  }
}

loadHealth();
