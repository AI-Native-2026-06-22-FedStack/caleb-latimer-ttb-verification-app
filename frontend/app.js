const MAX_IMAGE_BYTES = 10 * 1024 * 1024;
const ALLOWED_IMAGE_TYPES = new Set(["image/jpeg", "image/png", "image/webp"]);

const FIELDS = [
  { key: "brand_name", label: "Brand Name" },
  { key: "class_type", label: "Type of Product" },
  { key: "producer_name", label: "Producer or bottler" },
  { key: "country_of_origin", label: "Country" },
  { key: "alcohol_by_volume", label: "Alcohol percentage" },
  { key: "net_contents", label: "Bottle size" },
  { key: "government_warning", label: "Government Warning" },
];

const MESSAGE_TRANSLATIONS = {
  "Missing or blank value.": "The label reader did not find this item.",
  "Fuzzy match below threshold.": "The label text is too different.",
  "Country missing, unknown, or different.": "The country was missing or did not match.",
  "ABV missing, unparseable, or different.": "The alcohol percentage was missing or did not match.",
  "Net contents missing, unparseable, or different.": "The bottle size was missing or did not match.",
  "Government warning must match exactly, including case and punctuation.":
    "The warning text is not exactly the same.",
};

const form = document.querySelector("#verify-form");
const imageInput = document.querySelector("#image");
const previewWrapper = document.querySelector("#image-preview");
const previewImage = document.querySelector("#preview-image");
const previewDetails = document.querySelector("#preview-details");
const errorSummary = document.querySelector("#error-summary");
const loadingMessage = document.querySelector("#loading-message");
const results = document.querySelector("#results");
const submitButton = document.querySelector("#submit-button");
const resetButton = document.querySelector("#reset-button");

let previewUrl = null;

imageInput.addEventListener("change", () => {
  clearError();
  showImagePreview();
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();

  const validationErrors = validateForm();
  if (validationErrors.length > 0) {
    showError("Please fix these items before checking the label.", validationErrors);
    return;
  }

  await submitVerification();
});

form.addEventListener("reset", () => {
  if (previewUrl) {
    URL.revokeObjectURL(previewUrl);
    previewUrl = null;
  }

  window.setTimeout(() => {
    previewWrapper.hidden = true;
    previewImage.removeAttribute("src");
    previewDetails.textContent = "";
    clearError();
    results.hidden = true;
    results.replaceChildren();
    loadingMessage.hidden = true;
    submitButton.textContent = "Check Label";
  }, 0);
});

function showImagePreview() {
  const file = selectedImage();

  if (previewUrl) {
    URL.revokeObjectURL(previewUrl);
    previewUrl = null;
  }

  if (!file) {
    previewWrapper.hidden = true;
    previewImage.removeAttribute("src");
    previewDetails.textContent = "";
    return;
  }

  previewUrl = URL.createObjectURL(file);
  previewImage.src = previewUrl;
  previewDetails.textContent = `${file.name} (${formatFileSize(file.size)})`;
  previewWrapper.hidden = false;
}

function selectedImage() {
  return imageInput.files && imageInput.files.length > 0 ? imageInput.files[0] : null;
}

function validateForm() {
  const errors = [];
  const file = selectedImage();

  if (!file) {
    errors.push("Choose a label image.");
  } else {
    if (!ALLOWED_IMAGE_TYPES.has(file.type)) {
      errors.push("Use a JPEG, PNG, or WebP photo.");
    }
    if (file.size === 0) {
      errors.push("Choose a photo that is not empty.");
    }
    if (file.size > MAX_IMAGE_BYTES) {
      errors.push("The photo is too large. Choose a smaller photo.");
    }
  }

  for (const field of FIELDS) {
    const value = fieldElement(field.key).value.trim();
    if (!value) {
      errors.push(`${field.label} is required.`);
    }
  }

  return errors;
}

async function submitVerification() {
  setLoading(true);
  clearError();
  results.hidden = true;
  results.replaceChildren();

  const formData = new FormData();
  formData.append("image", selectedImage());
  formData.append("application_data", JSON.stringify(applicationData()));

  try {
    const response = await fetch("/verify", {
      method: "POST",
      body: formData,
      headers: { Accept: "application/json" },
    });
    const body = await readJsonResponse(response);

    if (!response.ok) {
      renderBackendError(response.status, body);
      return;
    }

    renderResults(body);
  } catch (error) {
    showError("The label could not be checked. Please try again.", [
      error instanceof Error ? error.message : "Network error.",
    ]);
  } finally {
    setLoading(false);
  }
}

function applicationData() {
  return Object.fromEntries(FIELDS.map((field) => [field.key, fieldElement(field.key).value.trim()]));
}

async function readJsonResponse(response) {
  try {
    return await response.json();
  } catch {
    return null;
  }
}

function renderBackendError(status, body) {
  const error = body && body.error ? body.error : null;
  const message = error ? plainBackendErrorMessage(error.code, error.message) : `The request failed with status ${status}.`;
  const details = Array.isArray(error?.details) ? error.details.map(plainDetail) : [];
  showError(message, details);
}

function plainBackendErrorMessage(code, fallback) {
  const messages = {
    vision_timeout: "The label reader took too long. Try a closer, clearer photo.",
    image_too_large: "The photo is too large. Choose a smaller photo.",
    unsupported_image_type: "Use a JPEG, PNG, or WebP photo.",
    vision_extraction_failed: "The label could not be read. Try again with a clearer photo.",
    vision_service_unavailable: "The label reader is not ready yet. Please try again later.",
    empty_image: "Choose a photo that is not empty.",
    invalid_request: "Please check the form and try again.",
    invalid_application_data: "Please fill in all application information.",
  };

  return messages[code] || fallback || "The label could not be checked. Please try again.";
}

function plainDetail(detail) {
  const replacements = {
    "image is required.": "Choose a label image.",
    "application_data is required.": "Fill in the application information.",
    "image must not be empty.": "Choose a photo that is not empty.",
  };

  return replacements[detail] || detail;
}

function renderResults(data) {
  const approved = data.verdict === "PASS";
  const banner = document.createElement("div");
  banner.className = approved ? "verdict verdict-approved" : "verdict verdict-review";
  banner.textContent = approved ? "APPROVED" : "NEEDS REVIEW";

  const summary = document.createElement("p");
  summary.className = "result-summary";
  summary.textContent = approved ? "Everything matched the label." : "Some items did not match. Check the red rows below.";

  const meta = document.createElement("p");
  meta.className = "result-meta";
  meta.textContent = resultMetaText(data);

  const list = document.createElement("div");
  list.className = "result-list";

  for (const result of data.results || []) {
    list.appendChild(renderFieldResult(result));
  }

  results.replaceChildren(banner, summary, meta, list);
  results.hidden = false;
  results.scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderFieldResult(result) {
  const row = document.createElement("article");
  row.className = result.status === "PASS" ? "result-row result-pass" : "result-row result-fail";

  const header = document.createElement("div");
  header.className = "result-row-header";

  const title = document.createElement("h3");
  title.textContent = fieldLabel(result.field);

  const badge = document.createElement("strong");
  badge.className = "status-badge";
  badge.textContent = result.status;

  header.append(title, badge);
  row.appendChild(header);

  if (result.status === "FAIL") {
    row.appendChild(detailBlock("You entered", displayValue(result.expected)));
    row.appendChild(detailBlock("Label shows", displayValue(result.actual)));
    row.appendChild(detailBlock("Why", plainComparisonMessage(result.message)));
  } else {
    const passed = document.createElement("p");
    passed.className = "pass-message";
    passed.textContent = "This item matched.";
    row.appendChild(passed);
  }

  return row;
}

function detailBlock(label, value) {
  const wrapper = document.createElement("div");
  wrapper.className = "result-detail";

  const labelElement = document.createElement("span");
  labelElement.textContent = label;

  const valueElement = document.createElement("p");
  valueElement.textContent = value;

  wrapper.append(labelElement, valueElement);
  return wrapper;
}

function plainComparisonMessage(message) {
  return MESSAGE_TRANSLATIONS[message] || message || "This item did not match.";
}

function resultMetaText(data) {
  const parts = [];

  if (typeof data.extracted_field_count === "number") {
    parts.push(`Found ${data.extracted_field_count} of 7 label items`);
  }

  if (data.extraction_status === "EMPTY") {
    parts.push("No label text was found");
  } else if (data.extraction_status === "PARTIAL") {
    parts.push("Some label text was found");
  }

  if (typeof data.latency_ms === "number") {
    parts.push(`Checked in ${(data.latency_ms / 1000).toFixed(1)} seconds`);
  }

  return parts.join(". ") || "Check complete.";
}

function showError(message, details = []) {
  const heading = document.createElement("strong");
  heading.textContent = message;
  const children = [heading];

  if (details.length > 0) {
    const list = document.createElement("ol");
    for (const detail of details) {
      const item = document.createElement("li");
      item.textContent = detail;
      list.appendChild(item);
    }
    children.push(list);
  }

  errorSummary.replaceChildren(...children);
  errorSummary.hidden = false;
  errorSummary.focus();
}

function clearError() {
  errorSummary.hidden = true;
  errorSummary.replaceChildren();
}

function setLoading(isLoading) {
  loadingMessage.hidden = !isLoading;
  submitButton.textContent = isLoading ? "Checking label..." : "Check Label";
  for (const control of form.elements) {
    control.disabled = isLoading;
  }
  resetButton.disabled = isLoading;
}

function fieldElement(key) {
  return document.querySelector(`#${key}`);
}

function fieldLabel(key) {
  return FIELDS.find((field) => field.key === key)?.label || key;
}

function displayValue(value) {
  if (typeof value !== "string" || !value.trim()) {
    return "Not found";
  }
  return value;
}

function formatFileSize(bytes) {
  if (bytes < 1024 * 1024) {
    return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
