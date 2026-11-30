const state = { length: null };

const lengthButtons = document.querySelectorAll(".length-btn");
const generateBtn = document.getElementById("generate");
const hint = document.getElementById("hint");
const voiceSelect = document.getElementById("voice");
const resolutionSelect = document.getElementById("resolution");
const topicInput = document.getElementById("topic");
const customMinutesInput = document.getElementById("customMinutes");
const noUploadInput = document.getElementById("noUpload");
const forceInput = document.getElementById("force");
const jobCard = document.getElementById("job-card");
const jobMeta = document.getElementById("job-meta");
const logEl = document.getElementById("log");
const historyEl = document.getElementById("history");

function generateLabel() {
  if (!state.length) return "Choose Short, Long, or enter a custom length";
  if (state.length === "long") return "Generate long video";
  if (state.length === "short") return "Generate short video";
  return `Generate ${state.length}-minute video`;
}

function updateGenerateButton() {
  generateBtn.disabled = !state.length;
  generateBtn.textContent = generateLabel();
}

function selectLength(length) {
  state.length = length;
  customMinutesInput.value = "";
  lengthButtons.forEach((btn) => btn.classList.toggle("selected", btn.dataset.length === length));
  updateGenerateButton();
}

lengthButtons.forEach((btn) => btn.addEventListener("click", () => selectLength(btn.dataset.length)));

customMinutesInput.addEventListener("input", () => {
  const minutes = parseFloat(customMinutesInput.value);
  if (customMinutesInput.value && minutes > 0) {
    state.length = String(minutes);
    lengthButtons.forEach((btn) => btn.classList.remove("selected"));
  } else {
    state.length = null;
  }
  updateGenerateButton();
});

async function loadVoices() {
  const res = await fetch("/api/voices");
  const data = await res.json();
  voiceSelect.innerHTML = "";
  const autoOption = document.createElement("option");
  autoOption.value = "";
  autoOption.textContent = `Default (${data.default})`;
  voiceSelect.appendChild(autoOption);
  for (const voice of data.voices) {
    const option = document.createElement("option");
    option.value = voice;
    option.textContent = voice;
    voiceSelect.appendChild(option);
  }
}

function statusLabel(status) {
  if (status === "queued") return "Queued";
  if (status === "running") return "Running";
  if (status === "done") return "Done";
  if (status === "failed") return "Failed";
  return status;
}

function lengthLabel(length) {
  if (length === "long") return "Long";
  if (length === "short") return "Short";
  return length ? `${length} min` : "";
}

function renderJobMeta(job) {
  const parts = [
    `<span class="pill status-${job.status}">${statusLabel(job.status)}</span>`,
    `<span class="pill">${escapeHtml(lengthLabel(job.length))}</span>`,
    `<span class="pill">${job.resolution}p</span>`,
  ];
  if (job.topic) parts.push(`<span class="pill">Topic: ${escapeHtml(job.topic)}</span>`);
  if (job.voice) parts.push(`<span class="pill">${escapeHtml(job.voice)}</span>`);
  if (job.noUpload) parts.push('<span class="pill">No upload</span>');
  if (job.force) parts.push('<span class="pill">Force</span>');
  if (job.error) parts.push(`<span class="pill status-failed">${escapeHtml(job.error)}</span>`);
  jobMeta.innerHTML = parts.join("");
}

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text;
  return div.innerHTML;
}

function watchJob(job) {
  jobCard.hidden = false;
  logEl.textContent = "";
  renderJobMeta(job);

  const source = new EventSource(`/api/jobs/${job.id}/stream`);
  source.addEventListener("log", (event) => {
    logEl.textContent += JSON.parse(event.data);
    logEl.scrollTop = logEl.scrollHeight;
  });
  source.addEventListener("status", (event) => {
    const data = JSON.parse(event.data);
    Object.assign(job, data);
    renderJobMeta(job);
    if (data.status === "done" || data.status === "failed") {
      source.close();
      generateBtn.disabled = false;
      generateBtn.textContent = generateLabel();
      hint.textContent = data.status === "done" ? "Done! See History below." : "The run failed — see the log above.";
      loadHistory();
    }
  });
  source.onerror = () => {
    // The connection also closes normally once the job finishes; nothing to do here.
  };
}

generateBtn.addEventListener("click", async () => {
  if (!state.length) return;
  generateBtn.disabled = true;
  generateBtn.textContent = "Starting…";
  hint.textContent = "";

  const body = {
    length: state.length,
    resolution: resolutionSelect.value,
    topic: topicInput.value,
    voice: voiceSelect.value,
    noUpload: noUploadInput.checked,
    force: forceInput.checked,
  };
  try {
    const res = await fetch("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!res.ok) throw new Error(`Server returned ${res.status}`);
    const job = await res.json();
    generateBtn.textContent = "Working…";
    hint.textContent = "This takes a few minutes: writing the script, narrating, rendering, then uploading.";
    watchJob(job);
  } catch (error) {
    generateBtn.disabled = false;
    generateBtn.textContent = generateLabel();
    hint.textContent = `Could not start: ${error.message}`;
  }
});

function formatSeconds(seconds) {
  if (!seconds && seconds !== 0) return "";
  const minutes = Math.floor(seconds / 60);
  const rest = Math.round(seconds % 60);
  return minutes > 0 ? `${minutes}m ${rest}s` : `${rest}s`;
}

async function loadHistory() {
  const res = await fetch("/api/history");
  const data = await res.json();
  if (!data.history.length) {
    historyEl.textContent = "No videos generated yet.";
    return;
  }
  historyEl.innerHTML = data.history
    .map((entry) => {
      const sub = [entry.date?.slice(0, 16).replace("T", " "), entry.length ?? "short", formatSeconds(entry.seconds), entry.privacy]
        .filter(Boolean)
        .join(" · ");
      const links = [];
      if (entry.url) links.push(`<a href="${entry.url}" target="_blank" rel="noopener">YouTube</a>`);
      if (entry.slug) {
        links.push(`<a href="/media/${entry.slug}/video.mp4" target="_blank" rel="noopener">Local video</a>`);
      }
      return `<div class="history-item">
        <div>
          <div class="history-title">${escapeHtml(entry.title ?? entry.slug ?? "Untitled")}</div>
          <div class="history-sub">${escapeHtml(sub)}</div>
        </div>
        <div class="history-links">${links.join("")}</div>
      </div>`;
    })
    .join("");
}

async function resumeInProgressJob() {
  const res = await fetch("/api/jobs");
  const data = await res.json();
  if (!data.current) return;
  const job = data.jobs.find((item) => item.id === data.current);
  if (job) {
    generateBtn.disabled = true;
    generateBtn.textContent = "Working…";
    hint.textContent = "A run is already in progress.";
    watchJob(job);
  }
}

loadVoices();
loadHistory();
resumeInProgressJob();
