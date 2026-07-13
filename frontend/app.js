const MAX_IMAGE_BYTES = 10 * 1024 * 1024;
let MAX_BATCH_ITEMS = 5;
const ALLOWED_IMAGE_TYPES = new Set(["image/jpeg", "image/png", "image/webp"]);
const PLACEHOLDER_IMAGE_SRC =
  "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='640' height='420' viewBox='0 0 640 420'%3E%3Crect width='640' height='420' fill='%23F0F4F8'/%3E%3Crect x='150' y='62' width='340' height='296' rx='18' fill='%23FFFFFF' stroke='%23005EA2' stroke-width='8'/%3E%3Cpath d='M232 158h176M232 208h176M232 258h128' stroke='%231A1A1A' stroke-width='16' stroke-linecap='round'/%3E%3Ccircle cx='428' cy='286' r='34' fill='%23005EA2'/%3E%3C/svg%3E";

const FIELDS = [
  { key: "brand_name", label: "Brand Name", kind: "input" },
  { key: "class_type", label: "Type of Product", kind: "input" },
  { key: "producer_name", label: "Producer or Bottler", kind: "input" },
  { key: "country_of_origin", label: "Country", kind: "input" },
  { key: "alcohol_by_volume", label: "Alcohol Percentage", kind: "number" },
  { key: "net_contents", label: "Bottle Size", kind: "input" },
  { key: "government_warning", label: "Government Warning", kind: "textarea" },
];

const ICONS = {
  check:
    '<svg class="button-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="M20 6 9 17l-5-5"></path></svg>',
  reset:
    '<svg class="button-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="M21 12a9 9 0 1 1-2.64-6.36"></path><path d="M21 3v6h-6"></path></svg>',
};

const MESSAGE_TRANSLATIONS = {
  "Missing or blank value.": "The label reader did not find this item.",
  "Fuzzy match below threshold.": "The label text is too different.",
  "Country missing, unknown, or different.": "The country was missing or did not match.",
  "ABV missing, unparseable, or different.": "The alcohol percentage was missing or did not match.",
  "Net contents missing, unparseable, or different.": "The bottle size was missing or did not match.",
  "Government warning must match exactly, including case and punctuation.":
    "The warning text is not exactly the same.",
};

const singleModeButton = document.querySelector("#single-mode-button");
const batchModeButton = document.querySelector("#batch-mode-button");
const singlePanel = document.querySelector("#single-panel");
const batchPanel = document.querySelector("#batch-panel");
const errorSummary = document.querySelector("#error-summary");

const singleForm = document.querySelector("#verify-form");
const imageInput = document.querySelector("#image");
const previewWrapper = document.querySelector("#image-preview");
const previewImage = document.querySelector("#preview-image");
const previewDetails = document.querySelector("#preview-details");
const loadingMessage = document.querySelector("#loading-message");
const results = document.querySelector("#results");
const submitButton = document.querySelector("#submit-button");
const resetButton = document.querySelector("#reset-button");

const batchForm = document.querySelector("#batch-form");
const batchCards = document.querySelector("#batch-cards");
const addBatchItemButton = document.querySelector("#add-batch-item-button");
const batchSubmitButton = document.querySelector("#batch-submit-button");
const batchProgress = document.querySelector("#batch-progress");
const batchResults = document.querySelector("#batch-results");

let previewUrl = null;
let batchNextId = 1;
let batchProgressTimer = null;
const batchPreviewUrls = new Map();

loadRuntimeConfig();
singleModeButton.addEventListener("click", () => setMode("single"));
batchModeButton.addEventListener("click", () => setMode("batch"));

imageInput.addEventListener("change", () => {
  clearError();
  showImagePreview();
});

singleForm.addEventListener("submit", async (event) => {
  event.preventDefault();

  const validationErrors = validateSingleForm();
  if (validationErrors.length > 0) {
    showError("Please fix these items before checking the label.", validationErrors);
    return;
  }

  await submitVerification();
});

singleForm.addEventListener("reset", () => {
  if (previewUrl) {
    URL.revokeObjectURL(previewUrl);
    previewUrl = null;
  }

  window.setTimeout(() => {
    showPlaceholderPreview();
    clearError();
    results.hidden = true;
    results.replaceChildren();
    loadingMessage.hidden = true;
    setButtonContent(submitButton, "Check Label", "check");
  }, 0);
});

addBatchItemButton.addEventListener("click", () => {
  clearError();
  addBatchCard();
});

batchForm.addEventListener("submit", async (event) => {
  event.preventDefault();

  const items = collectBatchItems();
  const validationErrors = validateBatchItems(items);
  if (validationErrors.length > 0) {
    showError("Please fix these items before checking the batch.", validationErrors);
    return;
  }

  await submitBatchVerification(items);
});

batchForm.addEventListener("reset", (event) => {
  event.preventDefault();
  resetBatchCards();
  clearError();
  batchResults.hidden = true;
  batchResults.replaceChildren();
  batchProgress.hidden = true;
});

resetBatchCards();

async function loadRuntimeConfig() {
  try {
    const response = await fetch("/health", { headers: { Accept: "application/json" } });
    if (!response.ok) {
      return;
    }

    const body = await response.json();
    if (body && Number.isInteger(body.batch_max_items) && body.batch_max_items > 0) {
      MAX_BATCH_ITEMS = body.batch_max_items;
      updateBatchCardNumbers();
    }
  } catch {
    return;
  }
}

function setMode(mode) {
  const singleActive = mode === "single";
  singlePanel.hidden = !singleActive;
  batchPanel.hidden = singleActive;
  singleModeButton.classList.toggle("mode-button-active", singleActive);
  batchModeButton.classList.toggle("mode-button-active", !singleActive);
  singleModeButton.setAttribute("aria-pressed", String(singleActive));
  batchModeButton.setAttribute("aria-pressed", String(!singleActive));
  clearError();
}

function showImagePreview() {
  const file = selectedImage();

  if (previewUrl) {
    URL.revokeObjectURL(previewUrl);
    previewUrl = null;
  }

  if (!file) {
    showPlaceholderPreview();
    return;
  }

  previewUrl = URL.createObjectURL(file);
  previewImage.src = previewUrl;
  previewImage.alt = "Selected label preview";
  previewDetails.textContent = `${file.name} (${formatFileSize(file.size)})`;
  previewWrapper.hidden = false;
}

function showPlaceholderPreview() {
  previewImage.src = PLACEHOLDER_IMAGE_SRC;
  previewImage.alt = "No label image selected";
  previewDetails.textContent = "No label image selected.";
  previewWrapper.hidden = false;
}

function selectedImage() {
  return imageInput.files && imageInput.files.length > 0 ? imageInput.files[0] : null;
}

function validateSingleForm() {
  const errors = [];
  validateImage(selectedImage(), "Label").forEach((error) => errors.push(error));

  for (const field of FIELDS) {
    const value = fieldElement(field.key).value.trim();
    if (!value) {
      errors.push(`${field.label} is required.`);
    } else if (field.key === "alcohol_by_volume" && !isValidAlcoholPercentage(value)) {
      errors.push("Alcohol percentage must be a number from 0 to 100.");
    }
  }

  return errors;
}

async function submitVerification() {
  setSingleLoading(true);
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
    setSingleLoading(false);
  }
}

function applicationData() {
  return Object.fromEntries(FIELDS.map((field) => [field.key, fieldElement(field.key).value.trim()]));
}

function addBatchCard() {
  if (batchCards.children.length >= MAX_BATCH_ITEMS) {
    showError(`You can check up to ${MAX_BATCH_ITEMS} labels at one time.`);
    return;
  }

  const id = String(batchNextId);
  batchNextId += 1;
  const card = createBatchCard(id);
  batchCards.appendChild(card);
  updateBatchCardNumbers();
}

function createBatchCard(id) {
  const card = document.createElement("article");
  card.className = "batch-card";
  card.dataset.batchId = id;

  const header = document.createElement("header");
  header.className = "batch-card-header";

  const title = document.createElement("h3");
  title.innerHTML = 'Label <span class="batch-card-number"></span>';

  const removeButton = document.createElement("button");
  removeButton.className = "remove-button";
  removeButton.type = "button";
  removeButton.textContent = "Remove";
  removeButton.addEventListener("click", () => removeBatchCard(card));

  header.append(title, removeButton);

  const imageSection = document.createElement("section");
  imageSection.className = "form-section";

  const imageHeading = document.createElement("h4");
  imageHeading.textContent = "Label Image File";

  const imageId = `batch-${id}-image`;
  const imageLabel = document.createElement("label");
  imageLabel.className = "file-picker";
  imageLabel.setAttribute("for", imageId);
  imageLabel.innerHTML = '<span class="file-picker-title">Choose Label Image</span><span class="file-picker-note">JPEG, PNG, or WebP</span>';

  const imageField = document.createElement("input");
  imageField.id = imageId;
  imageField.className = "batch-image-input";
  imageField.name = "images";
  imageField.type = "file";
  imageField.accept = "image/jpeg,image/png,image/webp";
  imageField.addEventListener("change", () => {
    clearError();
    showBatchImagePreview(card);
  });

  const preview = document.createElement("div");
  preview.className = "image-preview";
  preview.innerHTML = `<img alt="No label image selected" src="${PLACEHOLDER_IMAGE_SRC}"><p>No label image selected.</p>`;

  imageSection.append(imageHeading, imageLabel, imageField, preview);

  const detailsSection = document.createElement("section");
  detailsSection.className = "form-section";

  const detailsHeading = document.createElement("h4");
  detailsHeading.textContent = "Application Details";

  const fieldGrid = document.createElement("div");
  fieldGrid.className = "field-grid";
  for (const field of FIELDS.filter((item) => item.key !== "government_warning")) {
    fieldGrid.appendChild(createBatchField(id, field));
  }

  detailsSection.append(detailsHeading, fieldGrid, createBatchField(id, FIELDS.find((field) => field.key === "government_warning")));
  card.append(header, imageSection, detailsSection);
  return card;
}

function createBatchField(id, field) {
  const wrapper = document.createElement("label");
  wrapper.className = field.key === "government_warning" ? "field field-wide" : "field";

  const label = document.createElement("span");
  label.textContent = field.label;

  const control =
    field.kind === "textarea" ? document.createElement("textarea") : document.createElement("input");
  control.id = `batch-${id}-${field.key}`;
  control.dataset.field = field.key;
  control.name = field.key;
  control.required = true;
  if (field.kind === "textarea") {
    control.rows = 5;
  } else if (field.kind === "number") {
    control.type = "number";
    control.inputMode = "decimal";
    control.min = "0";
    control.max = "100";
    control.step = "0.1";
  } else {
    control.type = "text";
    control.autocomplete = "off";
  }

  wrapper.append(label, control);
  return wrapper;
}

function removeBatchCard(card) {
  if (batchCards.children.length <= 1) {
    return;
  }

  revokeBatchPreviewUrl(card.dataset.batchId);
  card.remove();
  clearError();
  updateBatchCardNumbers();
}

function resetBatchCards() {
  clearBatchPreviewUrls();
  batchCards.replaceChildren();
  batchNextId = 1;
  addBatchCard();
  setButtonContent(batchSubmitButton, "Check Batch", "check");
}

function updateBatchCardNumbers() {
  const cards = Array.from(batchCards.querySelectorAll(".batch-card"));
  cards.forEach((card, index) => {
    card.querySelector(".batch-card-number").textContent = String(index + 1);
    card.querySelector(".remove-button").disabled = cards.length === 1;
  });
  addBatchItemButton.disabled = cards.length >= MAX_BATCH_ITEMS;
}

function showBatchImagePreview(card) {
  const id = card.dataset.batchId;
  const file = selectedBatchImage(card);
  const preview = card.querySelector(".image-preview");
  const image = preview.querySelector("img");
  const details = preview.querySelector("p");

  revokeBatchPreviewUrl(id);

  if (!file) {
    image.src = PLACEHOLDER_IMAGE_SRC;
    image.alt = "No label image selected";
    details.textContent = "No label image selected.";
    preview.hidden = false;
    return;
  }

  const url = URL.createObjectURL(file);
  batchPreviewUrls.set(id, url);
  image.src = url;
  image.alt = "Selected label preview";
  details.textContent = `${file.name} (${formatFileSize(file.size)})`;
  preview.hidden = false;
}

function selectedBatchImage(card) {
  const input = card.querySelector(".batch-image-input");
  return input.files && input.files.length > 0 ? input.files[0] : null;
}

function revokeBatchPreviewUrl(id) {
  const url = batchPreviewUrls.get(id);
  if (url) {
    URL.revokeObjectURL(url);
    batchPreviewUrls.delete(id);
  }
}

function clearBatchPreviewUrls() {
  for (const url of batchPreviewUrls.values()) {
    URL.revokeObjectURL(url);
  }
  batchPreviewUrls.clear();
}

function collectBatchItems() {
  return Array.from(batchCards.querySelectorAll(".batch-card")).map((card, index) => {
    const data = {};
    for (const field of FIELDS) {
      data[field.key] = card.querySelector(`[data-field="${field.key}"]`).value.trim();
    }

    return {
      index,
      card,
      file: selectedBatchImage(card),
      data,
    };
  });
}

function validateBatchItems(items) {
  const errors = [];
  if (items.length === 0) {
    errors.push("Add at least one label.");
  }
  if (items.length > MAX_BATCH_ITEMS) {
    errors.push(`Check no more than ${MAX_BATCH_ITEMS} labels at one time.`);
  }

  for (const item of items) {
    const labelName = `Label ${item.index + 1}`;
    validateImage(item.file, labelName).forEach((error) => errors.push(error));

    for (const field of FIELDS) {
      if (!item.data[field.key]) {
        errors.push(`${labelName}: ${field.label} is required.`);
      } else if (field.key === "alcohol_by_volume" && !isValidAlcoholPercentage(item.data[field.key])) {
        errors.push(`${labelName}: Alcohol percentage must be a number from 0 to 100.`);
      }
    }
  }

  return errors;
}

function isValidAlcoholPercentage(value) {
  if (!/^\d+(\.\d+)?$/.test(value)) {
    return false;
  }
  const numericValue = Number(value);
  return Number.isFinite(numericValue) && numericValue >= 0 && numericValue <= 100;
}

function validateImage(file, labelName) {
  const errors = [];
  if (!file) {
    errors.push(`${labelName}: choose a label image.`);
    return errors;
  }
  if (!ALLOWED_IMAGE_TYPES.has(file.type)) {
    errors.push(`${labelName}: use a JPEG, PNG, or WebP photo.`);
  }
  if (file.size === 0) {
    errors.push(`${labelName}: choose a photo that is not empty.`);
  }
  if (file.size > MAX_IMAGE_BYTES) {
    errors.push(`${labelName}: the photo is too large. Choose a smaller photo.`);
  }
  return errors;
}

async function submitBatchVerification(items) {
  setBatchLoading(true);
  clearError();
  batchResults.hidden = true;
  batchResults.replaceChildren();
  batchProgressTimer = window.setTimeout(() => {
    batchProgress.hidden = false;
  }, 700);

  const formData = new FormData();
  const applicationPayload = [];
  for (const item of items) {
    formData.append("images", item.file);
    applicationPayload.push(item.data);
  }
  formData.append("application_data", JSON.stringify(applicationPayload));

  try {
    const response = await fetch("/verify/batch", {
      method: "POST",
      body: formData,
      headers: { Accept: "application/json" },
    });
    const body = await readJsonResponse(response);

    if (!response.ok) {
      renderBackendError(response.status, body);
      return;
    }

    renderBatchResults(body);
  } catch (error) {
    showError("The batch could not be checked. Please try again.", [
      error instanceof Error ? error.message : "Network error.",
    ]);
  } finally {
    clearBatchProgressTimer();
    batchProgress.hidden = true;
    setBatchLoading(false);
  }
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
    invalid_image: "The image file could not be opened. Choose a JPEG, PNG, or WebP photo.",
    vision_service_unavailable: "The label reader is not ready yet. Please try again later.",
    empty_image: "Choose a photo that is not empty.",
    invalid_request: "Please check the form and try again.",
    invalid_application_data: "Please fill in all application information.",
    batch_count_mismatch: "Each image needs one matching set of application details.",
    batch_too_large: `Check no more than ${MAX_BATCH_ITEMS} labels at one time.`,
  };

  return messages[code] || fallback || "The label could not be checked. Please try again.";
}

function plainDetail(detail) {
  const replacements = {
    "image is required.": "Choose a label image.",
    "images is required.": "Choose at least one label image.",
    "application_data is required.": "Fill in the application information.",
    "image must not be empty.": "Choose a photo that is not empty.",
    "Label Image File is required.": "Choose a label image.",
    "At least one Label Image File is required.": "Choose at least one label image.",
    "Application Details are required.": "Fill in the application information.",
    "Label Image File must not be empty.": "Choose a photo that is not empty.",
    "Application Details must be a JSON object.": "Fill in the application information.",
    "Application Details must be a JSON array.": "Fill in the application information for each label.",
  };

  return replacements[detail] || detail;
}

function renderResults(data) {
  const approved = data.verdict === "APPROVED";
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

function renderBatchResults(data) {
  const title = document.createElement("h2");
  title.textContent = "Batch Results";

  const summary = data.summary || { total: 0, passed: 0, needs_review: 0, errors: 0 };
  const summaryGrid = document.createElement("div");
  summaryGrid.className = "batch-summary-grid";
  summaryGrid.append(
    summaryTile("Passed", summary.passed, "summary-pass"),
    summaryTile("Needs Review", summary.needs_review, "summary-review"),
    summaryTile("Errors", summary.errors, "summary-error"),
    summaryTile("Total", summary.total, "summary-total"),
  );

  const meta = document.createElement("p");
  meta.className = "result-meta";
  meta.textContent =
    typeof data.latency_ms === "number" ? `Checked in ${(data.latency_ms / 1000).toFixed(1)} seconds` : "Check complete.";

  const list = document.createElement("div");
  list.className = "batch-result-list";
  for (const item of data.results || []) {
    list.appendChild(renderBatchItem(item));
  }

  batchResults.replaceChildren(title, summaryGrid, meta, list);
  batchResults.hidden = false;
  batchResults.scrollIntoView({ behavior: "smooth", block: "start" });
}

function summaryTile(label, value, className) {
  const tile = document.createElement("div");
  tile.className = `summary-tile ${className}`;

  const number = document.createElement("strong");
  number.textContent = String(value);

  const text = document.createElement("span");
  text.textContent = label;

  tile.append(number, text);
  return tile;
}

function renderBatchItem(item) {
  const wrapper = document.createElement("article");
  wrapper.className = `batch-result-item ${batchItemClass(item.status)}`;

  const header = document.createElement("div");
  header.className = "batch-result-header";

  const title = document.createElement("h3");
  title.textContent = `Label ${item.index + 1}: ${item.filename || "selected image"}`;

  const badge = document.createElement("strong");
  badge.className = "status-badge";
  badge.textContent = batchStatusText(item.status);

  header.append(title, badge);
  wrapper.appendChild(header);

  if (item.status === "ERROR") {
    const message = document.createElement("p");
    message.className = "batch-error-message";
    message.textContent = plainBackendErrorMessage(item.error?.code, item.error?.message);
    wrapper.appendChild(message);

    if (Array.isArray(item.error?.details) && item.error.details.length > 0) {
      const list = document.createElement("ol");
      list.className = "batch-error-details";
      for (const detail of item.error.details) {
        const listItem = document.createElement("li");
        listItem.textContent = plainDetail(detail);
        list.appendChild(listItem);
      }
      wrapper.appendChild(list);
    }
    return wrapper;
  }

  const result = item.result;
  const details = document.createElement("details");
  details.className = "batch-details";
  details.open = item.status !== "PASS";

  const summary = document.createElement("summary");
  summary.textContent = "View Details";

  const meta = document.createElement("p");
  meta.className = "result-meta";
  meta.textContent = resultMetaText(result || {});

  const list = document.createElement("div");
  list.className = "result-list";
  for (const fieldResult of result?.results || []) {
    list.appendChild(renderFieldResult(fieldResult));
  }

  details.append(summary, meta, list);
  wrapper.appendChild(details);
  return wrapper;
}

function batchItemClass(status) {
  if (status === "APPROVED") {
    return "batch-item-pass";
  }
  if (status === "NEEDS_REVIEW") {
    return "batch-item-review";
  }
  return "batch-item-error";
}

function batchStatusText(status) {
  if (status === "APPROVED") {
    return "APPROVED";
  }
  if (status === "NEEDS_REVIEW") {
    return "NEEDS REVIEW";
  }
  return "ERROR";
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
    if (result.field === "government_warning") {
      row.appendChild(detailBlock("Label shows", displayRawValue(result.actual)));
    } else {
      row.appendChild(detailBlock("Label shows", displayValue(result.actual)));
    }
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

function setSingleLoading(isLoading) {
  loadingMessage.hidden = !isLoading;
  setButtonContent(submitButton, isLoading ? "Checking label..." : "Check Label", isLoading ? null : "check");
  for (const control of singleForm.elements) {
    control.disabled = isLoading;
  }
  resetButton.disabled = isLoading;
}

function setBatchLoading(isLoading) {
  setButtonContent(batchSubmitButton, isLoading ? "Checking batch..." : "Check Batch", isLoading ? null : "check");
  addBatchItemButton.disabled = isLoading || batchCards.children.length >= MAX_BATCH_ITEMS;
  for (const control of batchForm.elements) {
    control.disabled = isLoading;
  }
}

function setButtonContent(button, label, iconName) {
  button.replaceChildren();
  if (iconName && ICONS[iconName]) {
    button.insertAdjacentHTML("beforeend", ICONS[iconName]);
  }
  const text = document.createElement("span");
  text.textContent = label;
  button.appendChild(text);
}

function clearBatchProgressTimer() {
  if (batchProgressTimer) {
    window.clearTimeout(batchProgressTimer);
    batchProgressTimer = null;
  }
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

function displayRawValue(value) {
  if (typeof value !== "string" || !value.length) {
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
