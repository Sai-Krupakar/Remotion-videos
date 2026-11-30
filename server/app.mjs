// Local control panel for scripts/pipeline.py: a page with "Generate Short" / "Generate Long"
// buttons that queue a pipeline run, stream its log live, and list past videos.
//
//   npm run web            then open http://localhost:4000
//
// Runs on 127.0.0.1 only (laptop use, not exposed to your network or the internet).
import { spawn } from "node:child_process";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import express from "express";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "..");
const AUTO_DIR = path.join(ROOT, "outputs", "auto");
const HISTORY_FILE = path.join(AUTO_DIR, "history.json");
const VOICES_DIR = path.join(ROOT, "voices");

const PORT = Number(process.env.PORT || 4000);
const PYTHON =
  [process.env.PIPELINE_PYTHON, path.join(ROOT, ".venv-local-video", "Scripts", "python.exe")].find((candidate) =>
    candidate && existsSync(candidate),
  ) ?? "python";

const MAX_LOG_CHARS = 400_000;

/** @typedef {{id: string, status: string, length: string, topic: string|null, voice: string|null,
 *   resolution: string, noUpload: boolean, log: string, createdAt: string, startedAt: string|null,
 *   finishedAt: string|null, exitCode: number|null, error: string|null, result: object|null}} Job */

/** @type {Map<string, Job>} */
const jobs = new Map();
/** @type {Job[]} */
const queue = [];
/** @type {Job|null} */
let current = null;
/** @type {Map<string, Set<import("express").Response>>} */
const subscribers = new Map();

function newId() {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}

function broadcast(job, event) {
  const subs = subscribers.get(job.id);
  if (!subs || subs.size === 0) return;
  const payload = JSON.stringify(event.data);
  const finished = event.type === "status" && (event.data.status === "done" || event.data.status === "failed");
  for (const res of subs) {
    res.write(`event: ${event.type}\ndata: ${payload}\n\n`);
    if (finished) res.end();
  }
  if (finished) subs.clear();
}

function appendLog(job, text) {
  job.log += text;
  if (job.log.length > MAX_LOG_CHARS) job.log = job.log.slice(job.log.length - MAX_LOG_CHARS);
  broadcast(job, { type: "log", data: text });
}

function readHistory() {
  if (!existsSync(HISTORY_FILE)) return [];
  try {
    return JSON.parse(readFileSync(HISTORY_FILE, "utf8"));
  } catch {
    return [];
  }
}

function pump() {
  if (current || queue.length === 0) return;
  current = queue.shift();
  runJob(current);
}

function runJob(job) {
  job.status = "running";
  job.startedAt = new Date().toISOString();
  broadcast(job, { type: "status", data: { status: job.status } });

  const args = ["-u", "scripts/pipeline.py", "--length", job.length, "--resolution", job.resolution];
  if (job.topic) args.push("--topic", job.topic);
  if (job.voice) args.push("--voice", job.voice);
  if (job.noUpload) args.push("--no-upload");
  if (job.force) args.push("--force");

  let child;
  try {
    child = spawn(PYTHON, args, {
      cwd: ROOT,
      // -u / PYTHONUNBUFFERED: without this, Python block-buffers stdout when piped, so the log would only
      // appear in bursts (or not at all until exit) instead of streaming live.
      env: { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONUTF8: "1", PYTHONUNBUFFERED: "1" },
    });
  } catch (error) {
    finishJob(job, "failed", null, error instanceof Error ? error.message : String(error));
    return;
  }

  child.stdout.on("data", (chunk) => appendLog(job, chunk.toString("utf8")));
  child.stderr.on("data", (chunk) => appendLog(job, chunk.toString("utf8")));
  child.on("error", (error) => finishJob(job, "failed", null, error.message));
  child.on("close", (code) => finishJob(job, code === 0 ? "done" : "failed", code, null));
}

function finishJob(job, status, exitCode, error) {
  job.status = status;
  job.exitCode = exitCode;
  job.error = error;
  job.finishedAt = new Date().toISOString();
  if (status === "done") {
    const history = readHistory();
    job.result = history[history.length - 1] ?? null;
  }
  broadcast(job, { type: "status", data: { status, exitCode, error, result: job.result } });
  current = null;
  pump();
}

function jobSummary(job) {
  const { log, ...rest } = job;
  return rest;
}

function listVoices() {
  const piper = existsSync(VOICES_DIR)
    ? readdirSync(VOICES_DIR)
        .filter((name) => name.endsWith(".onnx"))
        .map((name) => `piper:${name.slice(0, -5)}`)
        .sort()
    : [];
  return [...piper, "windows:David", "windows:Zira"];
}

const app = express();
app.use(express.json());
app.use(express.static(path.join(__dirname, "public")));
// Lets the browser preview/download finished videos and thumbnails directly.
app.use("/media", express.static(AUTO_DIR));

app.get("/api/voices", (_req, res) => {
  res.json({ voices: listVoices(), default: "piper:en_US-ryan-medium" });
});

app.get("/api/history", (_req, res) => {
  res.json({ history: readHistory().slice().reverse() });
});

app.get("/api/jobs", (_req, res) => {
  const all = [...jobs.values()].sort((a, b) => b.createdAt.localeCompare(a.createdAt));
  res.json({ jobs: all.map(jobSummary), current: current?.id ?? null });
});

app.get("/api/jobs/:id", (req, res) => {
  const job = jobs.get(req.params.id);
  if (!job) return res.status(404).json({ error: "Unknown job." });
  res.json(job);
});

function normalizeLength(value) {
  if (value === "short" || value === "long") return value;
  const minutes = Number(value);
  if (Number.isFinite(minutes) && minutes > 0) return String(minutes);
  return "short";
}

app.post("/api/jobs", (req, res) => {
  const body = req.body ?? {};
  const length = normalizeLength(body.length);
  const resolution = body.resolution === "720" ? "720" : "1080";
  const topic = typeof body.topic === "string" ? body.topic.trim().slice(0, 200) : "";
  const voice = typeof body.voice === "string" ? body.voice.trim().slice(0, 100) : "";
  const noUpload = body.noUpload === true;
  const force = body.force === true;

  const job = {
    id: newId(),
    status: "queued",
    length,
    resolution,
    topic: topic || null,
    voice: voice || null,
    noUpload,
    force,
    log: "",
    createdAt: new Date().toISOString(),
    startedAt: null,
    finishedAt: null,
    exitCode: null,
    error: null,
    result: null,
  };
  jobs.set(job.id, job);
  queue.push(job);
  pump();
  res.status(202).json(jobSummary(job));
});

app.get("/api/jobs/:id/stream", (req, res) => {
  const job = jobs.get(req.params.id);
  if (!job) return res.status(404).end();
  res.set({ "Content-Type": "text/event-stream", "Cache-Control": "no-cache", Connection: "keep-alive" });
  res.flushHeaders();
  res.write(`event: log\ndata: ${JSON.stringify(job.log)}\n\n`);
  res.write(
    `event: status\ndata: ${JSON.stringify({ status: job.status, exitCode: job.exitCode, error: job.error, result: job.result })}\n\n`,
  );
  if (job.status === "done" || job.status === "failed") {
    res.end();
    return;
  }
  if (!subscribers.has(job.id)) subscribers.set(job.id, new Set());
  subscribers.get(job.id).add(res);
  req.on("close", () => subscribers.get(job.id)?.delete(res));
});

app.listen(PORT, "127.0.0.1", () => {
  console.log(`Stickman video control panel: http://localhost:${PORT}`);
  console.log(`Using Python: ${PYTHON}`);
  if (!existsSync(path.join(ROOT, ".env"))) {
    console.log("No .env found yet. Copy .env.example to .env and set GEMINI_API_KEY before generating.");
  }
});
