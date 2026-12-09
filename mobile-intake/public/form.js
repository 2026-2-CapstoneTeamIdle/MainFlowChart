const form = document.querySelector("#request");
const fields = document.querySelector("#fields");
const picker = document.querySelector("#photo");
const preview = document.querySelector("#preview");
const removePhoto = document.querySelector("#remove");
const statusText = document.querySelector("#status");
const again = document.querySelector("#again");
const token = new URLSearchParams(location.hash.slice(1)).get("key");
const maxBytes = 10 * 1024 * 1024;
let previewUrl;
let submissionId;
let uploaded = false;
let trackingToken;
let trackingTimer;
const trackingPanel = document.querySelector("#tracking");
const trackingPhase = document.querySelector("#tracking-phase");
const trackingPercent = document.querySelector("#tracking-percent");
const trackingBar = document.querySelector("#tracking-bar");
const trackingNotice = document.querySelector("#tracking-notice");
const phases = {
  submitted: "접수 완료 · 데스크톱에서 받는 중",
  queued: "데스크톱에서 Generate를 누르면 시작합니다",
  analyzing_features: "기능 분석 중",
  awaiting_confirmation: "데스크톱에서 체크리스트 확인 대기 중",
  running: "게임 생성 및 검증 중",
  cancelling: "생성 중단 중",
  completed: "게임 생성 완료",
  failed: "게임 생성 실패 · 데스크톱에서 확인해 주세요",
  cancelled: "게임 생성 중단",
};
const trackingKey = "mainflow.mobile.receipt";

function showTracking() {
  form.hidden = true;
  trackingPanel.hidden = false;
  again.hidden = true;
  statusText.textContent = "";
  trackingPhase.textContent = phases.submitted;
  trackingPercent.textContent = "0%";
  trackingBar.value = 0;
  void refreshTracking();
}

async function refreshTracking() {
  const id = submissionId;
  let done = false;
  try {
    const result = await intake("status", { id, tracking_token: trackingToken });
    if (submissionId !== id) return;
    trackingPhase.textContent = phases[result.status] || "진행 상태 확인 중";
    trackingPercent.textContent = result.percent + "%";
    trackingBar.value = result.percent;
    trackingNotice.textContent = "";
    done = ["completed", "failed", "cancelled"].includes(result.status);
    again.hidden = !done;
  } catch {
    if (submissionId !== id) return;
    trackingNotice.textContent = "연결을 다시 확인하는 중입니다.";
  }
  if (!done) trackingTimer = setTimeout(refreshTracking, 3500);
}

function resetSubmission() {
  submissionId = undefined;
  trackingToken = undefined;
  uploaded = false;
}

function updatePreview() {
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  const file = picker.files[0];
  previewUrl = file ? URL.createObjectURL(file) : undefined;
  if (previewUrl) preview.src = previewUrl;
  else preview.removeAttribute("src");
  preview.hidden = !file;
  removePhoto.hidden = !file;
  document.querySelector("#empty").hidden = Boolean(file);
}

async function preparePhoto(file) {
  if (["image/png", "image/jpeg"].includes(file.type) && file.size <= maxBytes) return file;
  let bitmap;
  try {
    bitmap = await createImageBitmap(file);
    const canvas = document.createElement("canvas");
    const scale = Math.min(1, 2048 / Math.max(bitmap.width, bitmap.height));
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const photo = await new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", 0.9));
    if (photo && photo.size <= maxBytes) return photo;
  } catch {
    // Some devices cannot decode HEIC in the browser.
  } finally {
    bitmap?.close();
  }
  throw new Error("이 사진을 열 수 없습니다. 10 MiB 이하의 PNG 또는 JPG를 선택해 주세요.");
}

async function intake(action, body) {
  const response = await fetch("/api/intake?action=" + action, {
    method: "POST",
    headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.error || "전송에 실패했습니다. 다시 시도해 주세요.");
  return result;
}

if (!token) {
  fields.disabled = true;
  statusText.textContent = "데스크톱에 표시된 QR을 스캔해 요청 화면을 열어 주세요.";
}
document.querySelector("#pick").addEventListener("click", () => picker.click());
picker.addEventListener("change", updatePreview);
removePhoto.addEventListener("click", () => {
  picker.value = "";
  updatePreview();
  resetSubmission();
});
form.addEventListener("input", resetSubmission);
picker.addEventListener("change", resetSubmission);
form.addEventListener("submit", async event => {
  event.preventDefault();
  if (!token || fields.disabled) return;
  const data = Object.fromEntries(new FormData(form));
  const file = picker.files[0];
  if (data.image_style === "Custom" && !file) {
    statusText.textContent = "Custom 스타일에는 참고 사진이 필요합니다.";
    return;
  }
  submissionId ||= crypto.randomUUID();
  trackingToken ||= crypto.randomUUID();
  fields.disabled = true;
  statusText.textContent = file ? "사진과 요청을 보내는 중…" : "요청을 보내는 중…";
  try {
    const photo = file ? await preparePhoto(file) : null;
    const payload = { ...data, id: submissionId, photo_type: photo?.type || null };
    if (photo && !uploaded) {
      const { url } = await intake("upload", payload);
      const response = await fetch(url, {
        method: "PUT", headers: { "Content-Type": photo.type }, body: photo,
      });
      if (!response.ok) throw new Error("사진을 업로드하지 못했습니다. 다시 시도해 주세요.");
      uploaded = true;
    }
    await intake("submit", { ...payload, tracking_token: trackingToken });
    try {
      sessionStorage.setItem(trackingKey, JSON.stringify({ id: submissionId, token: trackingToken }));
    } catch {
      // Keep tracking in this tab when browser storage is unavailable.
    }
    showTracking();
  } catch (error) {
    statusText.textContent = error.message || "전송에 실패했습니다.";
  } finally {
    fields.disabled = false;
  }
});
again.addEventListener("click", () => {
  clearTimeout(trackingTimer);
  try { sessionStorage.removeItem(trackingKey); } catch { /* Optional browser storage. */ }
  trackingPanel.hidden = true;
  trackingNotice.textContent = "";
  form.reset();
  updatePreview();
  resetSubmission();
  form.hidden = false;
  again.hidden = true;
  statusText.textContent = "";
  form.elements.genre.focus();
});

if (token) {
  let receipt;
  try { receipt = JSON.parse(sessionStorage.getItem(trackingKey)); } catch { /* Start a fresh form. */ }
  if (receipt?.id && receipt?.token) {
    submissionId = receipt.id;
    trackingToken = receipt.token;
    showTracking();
  }
}
