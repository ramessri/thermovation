const STAGES = [
  { key: "frames", label: "Extracting frames" },
  { key: "calibrate", label: "Calibrating camera" },
  { key: "sfm", label: "Reconstructing 3D scene" },
  { key: "scale", label: "Recovering metric scale" },
  { key: "dims", label: "Computing room dimensions" },
  { key: "placement", label: "Recommending unit placement" },
];
const POLL_INTERVAL_MS = 3000;

const loginSection = document.getElementById("login-section");
const loginUser = document.getElementById("login-user");
const loginPass = document.getElementById("login-pass");
const loginBtn = document.getElementById("login-btn");
const loginError = document.getElementById("login-error");

const fileInput = document.getElementById("file-input");
const dropzoneLabel = document.getElementById("dropzone-label");
const submitBtn = document.getElementById("submit-btn");
const uploadSection = document.getElementById("upload-section");
const statusSection = document.getElementById("status-section");
const stageList = document.getElementById("stage-list");
const errorSection = document.getElementById("error-section");
const errorText = document.getElementById("error-text");
const resultSection = document.getElementById("result-section");
const statGrid = document.getElementById("stat-grid");
const imageGrid = document.getElementById("image-grid");

let pollTimer = null;
let selectedFile = null;

// --- Login (session cookie, set by the browser automatically on every request
// after this — no header wiring needed for /jobs, /files, or <img> tags) ---

async function hasSession() {
  const res = await fetch("/jobs/00000000-0000-0000-0000-000000000000");
  return res.status !== 401;
}

loginBtn.addEventListener("click", async () => {
  loginBtn.disabled = true;
  hide(loginError);
  try {
    const res = await fetch("/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: loginUser.value, password: loginPass.value }),
    });
    if (!res.ok) {
      show(loginError);
      return;
    }
    hide(loginSection);
    show(uploadSection);
  } finally {
    loginBtn.disabled = false;
  }
});

loginPass.addEventListener("keydown", (e) => {
  if (e.key === "Enter") loginBtn.click();
});

(async function init() {
  if (await hasSession()) {
    hide(loginSection);
    show(uploadSection);
  }
})();

function resetToLogin() {
  clearInterval(pollTimer);
  hide(uploadSection);
  hide(statusSection);
  hide(errorSection);
  hide(resultSection);
  loginUser.value = "";
  loginPass.value = "";
  show(loginSection);
}

fileInput.addEventListener("change", () => {
  selectedFile = fileInput.files[0] || null;
  dropzoneLabel.textContent = selectedFile ? selectedFile.name : "Choose a video (.mov / .mp4)";
  submitBtn.disabled = !selectedFile;
});

submitBtn.addEventListener("click", async () => {
  if (!selectedFile) return;
  submitBtn.disabled = true;
  submitBtn.textContent = "Uploading…";

  const form = new FormData();
  form.append("file", selectedFile);

  try {
    const res = await fetch("/jobs", { method: "POST", body: form });
    if (res.status === 401) {
      resetToLogin();
      return;
    }
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(body.detail || `upload failed (${res.status})`);
    }
    const { job_id } = await res.json();
    showStatus();
    pollJob(job_id);
  } catch (err) {
    submitBtn.disabled = false;
    submitBtn.textContent = "Upload & run";
    showError(err.message, null);
  }
});

document.getElementById("retry-btn").addEventListener("click", resetToUpload);
document.getElementById("new-btn").addEventListener("click", resetToUpload);

function resetToUpload() {
  clearInterval(pollTimer);
  selectedFile = null;
  fileInput.value = "";
  dropzoneLabel.textContent = "Choose a video (.mov / .mp4)";
  submitBtn.disabled = true;
  submitBtn.textContent = "Upload & run";
  hide(statusSection);
  hide(errorSection);
  hide(resultSection);
  show(uploadSection);
}

function pollJob(jobId) {
  const tick = async () => {
    let job;
    try {
      const res = await fetch(`/jobs/${jobId}`);
      if (res.status === 401) {
        clearInterval(pollTimer);
        resetToLogin();
        return;
      }
      if (!res.ok) throw new Error(`status check failed (${res.status})`);
      job = await res.json();
    } catch (err) {
      return; // transient network hiccup — next tick will retry
    }

    renderStages(job.stage);

    if (job.status === "done") {
      clearInterval(pollTimer);
      showResult(job.result);
    } else if (job.status === "failed") {
      clearInterval(pollTimer);
      showError(job.error || "pipeline failed with no error message", jobId);
    }
  };
  tick();
  pollTimer = setInterval(tick, POLL_INTERVAL_MS);
}

function renderStages(currentStage) {
  const currentIndex = STAGES.findIndex((s) => s.key === currentStage);
  stageList.innerHTML = STAGES.map((s, i) => {
    let cls = "pending";
    if (currentStage === "completed" || i < currentIndex) cls = "done";
    else if (i === currentIndex) cls = "active";
    return `<li class="${cls}">${s.label}</li>`;
  }).join("");
}

function showStatus() {
  hide(uploadSection);
  hide(errorSection);
  hide(resultSection);
  show(statusSection);
}

// Raw subprocess/traceback dumps are useful in Flower/docker logs but not to a
// teammate looking at the page — collapse anything that isn't one of our own
// short, curated messages into a generic note pointing at the job id.
function friendlyError(message, jobId) {
  const isCurated = message.length < 200 && !/Traceback|File "|\\|\//.test(message);
  if (isCurated) return message;
  const ref = jobId ? ` (job ${jobId})` : "";
  return `Pipeline failed unexpectedly${ref}. Ask a developer to check the worker logs or Flower for the full error.`;
}

function showError(message, jobId) {
  hide(uploadSection);
  hide(statusSection);
  hide(resultSection);
  errorText.textContent = friendlyError(message, jobId);
  show(errorSection);
}

function showResult(result) {
  hide(uploadSection);
  hide(statusSection);
  hide(errorSection);

  const report = (result && result.report) || {};
  statGrid.innerHTML = buildStats(report).join("");

  const images = (result && result.images) || [];
  const floorPlan = images.find((p) => p.includes("room_topdown"));
  const placementOverlay = images.find((p) => p.includes("placement_3d"));
  imageGrid.innerHTML = [floorPlan, placementOverlay]
    .filter(Boolean)
    .map((p) => `<figure><img src="/files/${p}" loading="lazy"><figcaption>${p.includes("room_topdown") ? "Floor plan" : "Placement recommendation"}</figcaption></figure>`)
    .join("");

  show(resultSection);
}

function buildStats(report) {
  const stats = [];
  const dims = report.room_dims;
  if (dims) {
    const bound = dims.height_is_lower_bound ? "≥" : "";
    stats.push(stat("Room", `${dims.length_cm.toFixed(0)} × ${dims.width_cm.toFixed(0)} × ${bound}${dims.height_cm.toFixed(0)} cm`));
    if (!dims.footprint_reliable) stats.push(stat("Footprint confidence", "low"));
  }
  if (report.scale) {
    stats.push(stat("Scale", `${report.scale.cm_per_unit.toFixed(2)} cm/unit`));
  }
  const best = report.placement && report.placement.top3 && report.placement.top3[0];
  if (best) {
    stats.push(stat("Distance to Rücklauf", `${best.dist_to_rucklauf_cm.toFixed(0)} cm`));
    stats.push(stat("Clearance", `${best.clearance_cm.toFixed(0)} cm`));
    stats.push(stat("Mount height", `${best.mount_height_cm.toFixed(0)} cm`));
  } else if (report.placement_skipped) {
    stats.push(stat("Placement", "no reliable wall found"));
  }
  return stats;
}

function stat(label, value) {
  return `<div class="stat"><span class="stat-value">${value}</span><span class="stat-label">${label}</span></div>`;
}

function show(el) { el.hidden = false; }
function hide(el) { el.hidden = true; }

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js");
  });
}
