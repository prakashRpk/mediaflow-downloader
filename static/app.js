const fetchForm = document.getElementById("fetch-form");
const urlInput = document.getElementById("url-input");
const pasteBtn = document.getElementById("paste-btn");
const fetchBtn = document.getElementById("fetch-btn");
const fetchSpinner = document.getElementById("fetch-spinner");
const errorBox = document.getElementById("error-box");

const resultCard = document.getElementById("result-card");
const platformBadge = document.getElementById("platform-badge");
const videoThumb = document.getElementById("video-thumb");
const videoDuration = document.getElementById("video-duration");
const videoTitle = document.getElementById("video-title");
const videoUploader = document.getElementById("video-uploader");

const formatTabs = document.getElementById("format-tabs");
const qualitySelect = document.getElementById("quality-select");
const downloadBtn = document.getElementById("download-btn");

const progressWrap = document.getElementById("progress-wrap");
const progressStatus = document.getElementById("progress-status");
const progressPct = document.getElementById("progress-pct");
const progressBar = document.getElementById("progress-bar");
const progressMeta = document.getElementById("progress-meta");

let currentVideoInfo = null;
let currentFormat = "mp4";
let currentType = "video";
let pollTimer = null;

function showError(msg) {
  errorBox.textContent = msg;
  errorBox.classList.remove("hidden");
}

function clearError() {
  errorBox.textContent = "";
  errorBox.classList.add("hidden");
}

function setFetching(loading) {
  fetchBtn.disabled = loading;
  fetchSpinner.classList.toggle("hidden", !loading);
  fetchBtn.querySelector(".btn-text").textContent = loading ? "Fetching..." : "Fetch Video";
}

function populateQualities() {
  if (!currentVideoInfo) return;
  qualitySelect.innerHTML = "";

  if (currentFormat === "wav") {
    const opt = document.createElement("option");
    opt.value = "best";
    opt.textContent = "Lossless WAV (Best Audio)";
    qualitySelect.appendChild(opt);
    return;
  }

  const list =
    currentType === "video"
      ? currentVideoInfo.video_qualities
      : currentVideoInfo.audio_qualities;

  list.forEach((item) => {
    const opt = document.createElement("option");
    opt.value = item.value;
    opt.textContent = item.size ? `${item.label} (~${item.size})` : item.label;
    qualitySelect.appendChild(opt);
  });
}

pasteBtn.addEventListener("click", async () => {
  try {
    const text = await navigator.clipboard.readText();
    if (text) {
      urlInput.value = text.trim();
      urlInput.focus();
    }
  } catch {
    showError("Clipboard permission denied. Please paste manually using Ctrl+V.");
  }
});

formatTabs.addEventListener("click", (e) => {
  const btn = e.target.closest(".format-btn");
  if (!btn) return;

  formatTabs.querySelectorAll(".format-btn").forEach((b) => b.classList.remove("active"));
  btn.classList.add("active");

  currentFormat = btn.dataset.format;
  currentType = btn.dataset.type;
  populateQualities();
});

fetchForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  clearError();

  const url = urlInput.value.trim();
  if (!url) {
    showError("Please paste a valid YouTube link.");
    return;
  }

  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
  progressWrap.classList.add("hidden");
  resultCard.classList.add("hidden");
  setFetching(true);

  try {
    const res = await fetch("/api/info", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "Failed to fetch video info.");
    }

    currentVideoInfo = data;
    if (data.platform) {
      platformBadge.textContent = data.platform;
      platformBadge.className = `platform-badge ${data.platform.toLowerCase()}`;
    } else {
      platformBadge.className = "platform-badge hidden";
    }
    videoThumb.src = data.thumbnail || "";
    videoDuration.textContent = data.duration_string || "";
    videoDuration.classList.toggle("hidden", !data.duration_string);
    videoTitle.textContent = data.title;
    videoUploader.textContent = `Channel: ${data.uploader}`;

    populateQualities();
    resultCard.classList.remove("hidden");
    downloadBtn.disabled = false;
  } catch (err) {
    showError(err.message || "Unable to load video details.");
  } finally {
    setFetching(false);
  }
});

downloadBtn.addEventListener("click", async () => {
  clearError();
  const url = urlInput.value.trim();
  const quality = qualitySelect.value;

  downloadBtn.disabled = true;
  progressWrap.classList.remove("hidden");
  progressStatus.textContent = "Starting download...";
  progressPct.textContent = "0%";
  progressBar.style.width = "0%";
  progressMeta.textContent = "";

  try {
    const res = await fetch("/api/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url,
        format: currentFormat,
        quality,
      }),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "Failed to start download.");
    }

    const jobId = data.job_id;
    pollTimer = setInterval(async () => {
      try {
        const progRes = await fetch(`/api/progress/${jobId}`);
        const prog = await progRes.json();
        if (!progRes.ok) {
          throw new Error(prog.detail || "Progress check failed.");
        }

        const pct = prog.progress ?? 0;
        progressPct.textContent = `${pct}%`;
        progressBar.style.width = `${pct}%`;

        if (prog.status === "downloading") {
          progressStatus.textContent = "Downloading media...";
          const parts = [];
          if (prog.speed) parts.push(`Speed: ${prog.speed}/s`);
          if (prog.eta !== null && prog.eta !== undefined) parts.push(`ETA: ${prog.eta}s`);
          progressMeta.textContent = parts.join(" • ");
        } else if (prog.status === "processing") {
          progressStatus.textContent = "Merging & converting with FFmpeg...";
          progressMeta.textContent = "Almost done, please wait...";
        } else if (prog.status === "ready") {
          clearInterval(pollTimer);
          pollTimer = null;
          progressStatus.textContent = "Ready! Saving file...";
          progressPct.textContent = "100%";
          progressBar.style.width = "100%";
          progressMeta.textContent = prog.filename || "";
          downloadBtn.disabled = false;

          // Trigger browser file download
          const a = document.createElement("a");
          a.href = `/api/file/${jobId}`;
          a.download = prog.filename || "download";
          document.body.appendChild(a);
          a.click();
          a.remove();
        } else if (prog.status === "error") {
          clearInterval(pollTimer);
          pollTimer = null;
          progressWrap.classList.add("hidden");
          downloadBtn.disabled = false;
          showError(prog.error || "Download failed.");
        }
      } catch (err) {
        clearInterval(pollTimer);
        pollTimer = null;
        downloadBtn.disabled = false;
        showError(err.message);
      }
    }, 600);
  } catch (err) {
    downloadBtn.disabled = false;
    progressWrap.classList.add("hidden");
    showError(err.message || "Download failed to start.");
  }
});
