import type { Provider } from "./types.js";
import { baseUrlFor, isValidEnvName } from "./snippets.js";

export interface EndpointCheck {
  provider: string;
  url: string;
  ok: boolean;
  status: number | null;
  latency_ms: number | null;
  authenticated: boolean;
  key_env_var: string | null;
  key_present: boolean;
  model_count: number | null;
  sample_models: string[];
  error: string | null;
  hint: string | null;
}

const MAX_BODY_BYTES = 2_000_000;

function redact(text: string, secrets: string[]): string {
  let out = text;
  for (const s of secrets) if (s && s.length >= 4) out = out.split(s).join("***");
  return out;
}

/** Read a response body as text, stopping (and cancelling) at `maxBytes`. */
async function readCapped(res: Response, maxBytes: number): Promise<string> {
  if (!res.body) return (await res.text()).slice(0, maxBytes);
  const reader = res.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!value) continue;
      total += value.byteLength;
      if (total > maxBytes) {
        chunks.push(value.subarray(0, value.byteLength - (total - maxBytes)));
        await reader.cancel().catch(() => {});
        break;
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
  return Buffer.concat(chunks).toString("utf8");
}

/**
 * GET {base_url}/models. The key is read only from the provider's own
 * `env_variable` in the catalog (never passed as an argument, never logged,
 * never echoed). A caller-supplied `keyEnv` that names any other variable is
 * rejected, so this tool cannot be used to exfiltrate arbitrary environment
 * variables (e.g. cloud credentials) to a provider endpoint. Providers with
 * no catalog env var are always checked unauthenticated. Redirects are not
 * followed.
 */
export async function checkEndpoint(
  p: Provider,
  opts: { keyEnv?: string; timeoutMs?: number; useKey?: boolean; fetchImpl?: typeof fetch } = {},
): Promise<EndpointCheck> {
  const catalogEnv = p.env_variable && isValidEnvName(p.env_variable) ? p.env_variable : null;
  if (opts.keyEnv !== undefined && opts.keyEnv !== catalogEnv) {
    throw new Error(
      catalogEnv
        ? `key_env must be the provider's own env var (${catalogEnv} for ${p.slug}); refusing to read "${opts.keyEnv}" and send it to ${p.slug}.`
        : `${p.slug} has no API key env var in the catalog; refusing to read "${opts.keyEnv}" and send it to ${p.slug}. Omit key_env to check unauthenticated.`,
    );
  }
  const { url: base } = baseUrlFor(p);
  const keyEnv = catalogEnv;
  const key = opts.useKey === false || !keyEnv ? undefined : process.env[keyEnv];
  const secrets = key ? [key] : [];
  const result: EndpointCheck = {
    provider: p.slug,
    url: redact(`${base}/models`, secrets),
    ok: false,
    status: null,
    latency_ms: null,
    authenticated: !!key,
    key_env_var: keyEnv,
    key_present: !!key,
    model_count: null,
    sample_models: [],
    error: null,
    hint: null,
  };
  if (!/^https?:\/\//i.test(base) || /[<{]/.test(base)) {
    result.error = redact(`No callable base URL in the catalog for ${p.slug} ("${p.api_base_url}").`, secrets);
    return result;
  }
  const headers: Record<string, string> = { accept: "application/json", "user-agent": "all-ai-provider-list-mcp" };
  if (key) {
    if (p.slug === "anthropic") {
      headers["x-api-key"] = key;
      headers["anthropic-version"] = "2023-06-01";
    } else {
      headers.authorization = `Bearer ${key}`;
    }
  }
  const timeoutMs = Math.min(Math.max(opts.timeoutMs ?? 8000, 500), 30000);
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  const started = Date.now();
  try {
    const res = await (opts.fetchImpl ?? fetch)(`${base}/models`, { headers, signal: ctrl.signal, redirect: "manual" });
    result.latency_ms = Date.now() - started;
    result.status = res.status;
    result.ok = res.ok;
    const text = await readCapped(res, MAX_BODY_BYTES);
    if (res.ok) {
      try {
        const json = JSON.parse(text) as { data?: Array<{ id?: string; name?: string }>; models?: Array<{ id?: string; name?: string }> };
        const list = Array.isArray(json.data) ? json.data : Array.isArray(json.models) ? json.models : Array.isArray(json) ? (json as Array<{ id?: string; name?: string }>) : null;
        if (list) {
          const ids = list.map((m) => (typeof m === "string" ? m : m?.id ?? m?.name)).filter((x): x is string => typeof x === "string");
          result.model_count = ids.length;
          result.sample_models = ids.slice(0, 15).map((id) => redact(id, secrets));
        }
      } catch {
        result.hint = "Endpoint answered but the body was not JSON.";
      }
    } else if (res.status === 401 || res.status === 403) {
      result.hint = key
        ? `The endpoint rejected the key from ${keyEnv}. Check that it is valid.`
        : `The endpoint needs a key. Set ${keyEnv ?? "the provider's API key env var"} in the MCP server's environment and retry.`;
    } else if (res.status === 404) {
      result.hint = "This provider does not expose GET /models at this base URL (common for non-OpenAI-compatible APIs).";
    } else if (res.status >= 300 && res.status < 400) {
      result.hint = redact(`Redirect to ${res.headers.get("location") ?? "another URL"} (not followed).`, secrets);
    } else {
      result.error = redact(text.slice(0, 300), secrets);
    }
  } catch (err) {
    result.latency_ms = Date.now() - started;
    const e = err as Error & { cause?: { code?: string } };
    result.error = e.name === "AbortError" ? `Timed out after ${timeoutMs} ms` : redact(`${e.message}${e.cause?.code ? ` (${e.cause.code})` : ""}`, secrets);
    if (p.local) result.hint = redact(`${p.name} runs locally. Is it running on ${base}?`, secrets);
  } finally {
    clearTimeout(timer);
  }
  return result;
}
