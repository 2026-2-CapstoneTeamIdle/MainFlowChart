import { createHash, timingSafeEqual } from "node:crypto";

const bucket = "mobile-references";
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const choices = {
  genre: ["플랫포머", "타워 디펜스", "카드", "뱀서류"],
  viewpoint: ["사이드뷰", "탑다운", "쿼터뷰", "고정 화면"],
  image_style: ["Pixel Art", "Anime", "Cartoon", "Realistic", "Low Poly", "Custom"],
  mood_style: ["Cyberpunk", "Medieval", "Modern", "Fantasy", "Horror", "Cozy"],
};
const types = ["image/png", "image/jpeg"];
const jobStatuses = new Set([
  "analyzing_features", "awaiting_confirmation", "running", "cancelling",
  "completed", "failed", "cancelled",
]);
const trackingHash = value => createHash("sha256").update(value).digest("hex");

class IntakeError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

function authorized(request, secret) {
  if (!secret || secret.length < 24) return false;
  const actual = Buffer.from(request.headers.get("authorization") || "");
  const expected = Buffer.from("Bearer " + secret);
  return actual.length === expected.length && timingSafeEqual(actual, expected);
}

const reply = (body, status = 200) => Response.json(body, {
  status, headers: { "Cache-Control": "no-store" },
});

async function supabase(path, { body, headers, ...options } = {}) {
  const key = process.env.SUPABASE_SERVICE_ROLE_KEY;
  const base = process.env.SUPABASE_URL;
  if (!base || !key) throw new IntakeError(503, "접수 서버 저장소가 설정되지 않았습니다.");
  const response = await fetch(base.replace(/\/$/, "") + path, {
    ...options,
    headers: { apikey: key, Authorization: "Bearer " + key, "Content-Type": "application/json", ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(10000),
  });
  if (!response.ok) {
    console.error("Intake storage request failed", options.method || "GET", response.status);
    throw new IntakeError(502, "저장소에 연결하지 못했습니다. 다시 시도해 주세요.");
  }
  return response;
}

function photoPath(id, type) {
  return bucket + "/" + id + (type === "image/png" ? ".png" : ".jpg");
}

function storageUrl(path, prefix) {
  const url = new URL(path, process.env.SUPABASE_URL);
  if (!url.pathname.startsWith("/storage/v1/")) {
    url.pathname = "/storage/v1" + url.pathname;
  }
  if (url.origin !== new URL(process.env.SUPABASE_URL).origin || !url.pathname.startsWith(prefix)) {
    throw new IntakeError(502, "사진 주소를 만들지 못했습니다.");
  }
  return url.href;
}

async function handle(request) {
  const action = new URL(request.url).searchParams.get("action");
  if (request.method !== "POST") return reply({ error: "POST 요청만 지원합니다." }, 405);
  const desktop = ["list", "ack", "progress"].includes(action);
  if (!authorized(request, process.env[desktop ? "MOBILE_INTAKE_DESKTOP_TOKEN" : "MOBILE_INTAKE_SUBMIT_TOKEN"])) {
    return reply({ error: "접수 권한이 없습니다. 데스크톱에서 표시한 QR을 확인해 주세요." }, 401);
  }
  if (action === "list") {
    const response = await supabase("/rest/v1/mobile_requests?received_at=is.null&select=id,draft,photo_type&order=created_at.asc,id.asc&limit=10");
    const rows = await response.json();
    for (const row of rows) {
      if (!row.photo_type) continue;
      const path = photoPath(row.id, row.photo_type);
      try {
        const signed = await supabase("/storage/v1/object/sign/" + path, { method: "POST", body: { expiresIn: 300 } });
        row.photo_url = storageUrl((await signed.json()).signedURL, "/storage/v1/object/sign/");
      } catch {
        row.photo_error = "참고 사진을 읽지 못했습니다.";
      }
    }
    return reply({ requests: rows.map(({ draft, ...row }) => ({
      ...row,
      draft: Object.fromEntries(
        [...Object.keys(choices), "condition"].map(field => [field, draft[field]]),
      ),
    })) });
  }
  const data = await request.json().catch(() => null);
  if (typeof data?.id !== "string" || !uuid.test(data.id)) throw new IntakeError(400, "요청 ID가 올바르지 않습니다.");
  const { id } = data;
  if (action === "status" || action === "progress") {
    const result = await supabase("/rest/v1/mobile_requests?id=eq." + id + "&select=draft,received_at");
    const [row] = await result.json();
    const draft = row?.draft;
    if (action === "status") {
      if (typeof data.tracking_token !== "string" || !uuid.test(data.tracking_token)
          || draft?.tracking_hash !== trackingHash(data.tracking_token)) {
        return reply({ error: "요청의 진행 정보를 찾을 수 없습니다." }, 404);
      }
      return reply(draft.progress || { status: row.received_at ? "queued" : "submitted", percent: 0 });
    }
    if (!jobStatuses.has(data.status) || !Number.isInteger(data.percent)
        || data.percent < 0 || data.percent > 100) {
      throw new IntakeError(400, "지원하지 않는 진행 상태입니다.");
    }
    if (draft?.tracking_hash) {
      draft.progress = { status: data.status, percent: data.percent };
      await supabase("/rest/v1/mobile_requests?id=eq." + id, {
        method: "PATCH", body: { draft },
      });
    }
    return reply({ ok: true });
  }
  if (action === "ack") {
    await supabase("/rest/v1/mobile_requests?id=eq." + id + "&received_at=is.null", {
      method: "PATCH", body: { received_at: new Date().toISOString() },
    });
    return reply({ ok: true });
  }
  if (data.photo_type != null && !types.includes(data.photo_type)) throw new IntakeError(400, "PNG 또는 JPG를 선택해 주세요.");
  const type = data.photo_type || null;
  if (action === "upload") {
    if (!type) throw new IntakeError(400, "사진 형식이 필요합니다.");
    const signed = await supabase("/storage/v1/object/upload/sign/" + photoPath(id, type), { method: "POST", body: {} });
    return reply({ url: storageUrl((await signed.json()).url, "/storage/v1/object/upload/sign/") });
  }
  if (action !== "submit") return reply({ error: "지원하지 않는 요청입니다." }, 404);
  if (typeof data.tracking_token !== "string" || !uuid.test(data.tracking_token)) {
    throw new IntakeError(400, "요청 정보를 다시 불러온 뒤 전송해 주세요.");
  }
  const draft = { tracking_hash: trackingHash(data.tracking_token) };
  for (const [field, values] of Object.entries(choices)) {
    if (!values.includes(data[field])) throw new IntakeError(400, "선택 항목을 확인해 주세요.");
    draft[field] = data[field];
  }
  draft.condition = typeof data.condition === "string" ? data.condition.trim() : "";
  if (!draft.condition || draft.condition.length > 4000) throw new IntakeError(400, "Condition을 1~4000자로 입력해 주세요.");
  if (draft.image_style === "Custom" && !type) throw new IntakeError(400, "Custom 스타일에는 참고 사진이 필요합니다.");
  if (type) {
    const photo = await supabase("/storage/v1/object/authenticated/" + photoPath(id, type), { method: "HEAD" });
    const size = Number(photo.headers.get("content-length"));
    if (size < 1 || size > 10 * 1024 * 1024 || photo.headers.get("content-type")?.split(";")[0] !== type) {
      throw new IntakeError(400, "10 MiB 이하의 PNG 또는 JPG를 선택해 주세요.");
    }
  }
  await supabase("/rest/v1/mobile_requests?on_conflict=id", {
    method: "POST",
    headers: { Prefer: "resolution=ignore-duplicates,return=minimal" },
    body: { id, draft, photo_type: type },
  });
  return reply({ ok: true }, 201);
}

export default {
  async fetch(request) {
    try {
      return await handle(request);
    } catch (error) {
      if (error instanceof IntakeError) return reply({ error: error.message }, error.status);
      console.error("Mobile intake failed", error.name);
      return reply({ error: "접수 서버에 일시적인 문제가 있습니다. 다시 시도해 주세요." }, 502);
    }
  },
};
