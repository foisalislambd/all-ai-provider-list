import type { Provider } from "./types.js";

export const SNIPPET_LANGUAGES = [
  "python-openai",
  "python-anthropic",
  "node-openai",
  "curl",
  "langchain-python",
  "langchain-js",
  "vercel-ai-sdk",
  "litellm",
] as const;
export type SnippetLanguage = (typeof SNIPPET_LANGUAGES)[number];

/** LiteLLM native provider prefixes for providers LiteLLM supports directly. */
const LITELLM_PREFIX: Record<string, string> = {
  openai: "openai",
  anthropic: "anthropic",
  groq: "groq",
  mistral: "mistral",
  deepseek: "deepseek",
  together: "together_ai",
  fireworks: "fireworks_ai",
  cohere: "cohere",
  "google-ai-studio": "gemini",
  "vertex-ai": "vertex_ai",
  xai: "xai",
  perplexity: "perplexity",
  deepinfra: "deepinfra",
  openrouter: "openrouter",
  cerebras: "cerebras",
  ollama: "ollama_chat",
  "nvidia-nim": "nvidia_nim",
  huggingface: "huggingface",
  replicate: "replicate",
  sambanova: "sambanova",
  bedrock: "bedrock",
  "azure-openai": "azure",
  "cloudflare-workers-ai": "cloudflare",
  voyage: "voyage",
  ai21: "ai21",
  moonshot: "moonshot",
  dashscope: "dashscope",
  nebius: "nebius",
  novita: "novita",
  hyperbolic: "hyperbolic",
  "lm-studio": "lm_studio",
  vllm: "hosted_vllm",
  "github-models": "github",
  friendli: "friendliai",
  xinference: "xinference",
  watsonx: "watsonx",
  datarobot: "datarobot",
};

/**
 * Some catalog base URLs are the vendor's native API root; their OpenAI-compatible
 * endpoint lives at a different path. Snippets use the OpenAI-compatible one.
 */
const OPENAI_COMPAT_BASE: Record<string, { url: string; note: string }> = {
  "google-ai-studio": {
    url: "https://generativelanguage.googleapis.com/v1beta/openai",
    note: "Gemini's OpenAI-compatible endpoint is under /v1beta/openai.",
  },
  anthropic: {
    url: "https://api.anthropic.com/v1",
    note: "Anthropic's OpenAI SDK compatibility layer (/v1) covers basic chat; use the native Messages API for full features.",
  },
};

/** A name that is safe unquoted in shell, Python, JS (`process.env.NAME`), and .env files. */
export function isValidEnvName(name: string): boolean {
  return /^[A-Z_][A-Z0-9_]*$/.test(name);
}

/**
 * The env var snippets should reference. A catalog `env_variable` is used only
 * when it is a valid identifier; anything else (quotes, newlines, shell
 * metacharacters, lowercase) is ignored and a safe name is derived from the
 * slug instead, so catalog data can never break out of generated code.
 * Digit-leading slugs get a PROVIDER_ prefix (9router -> PROVIDER_9ROUTER_API_KEY).
 */
export function envVarFor(p: Provider): string {
  if (p.env_variable && isValidEnvName(p.env_variable)) return p.env_variable;
  let stem = p.slug.toUpperCase().replace(/[^A-Z0-9]+/g, "_").replace(/^_+|_+$/g, "");
  if (!stem) stem = "PROVIDER";
  if (/^[0-9]/.test(stem)) stem = `PROVIDER_${stem}`;
  return `${stem}_API_KEY`;
}

/** JSON string literal: valid (and safely escaped) in both JS and Python. */
function lit(value: string): string {
  return JSON.stringify(value);
}

/** POSIX shell single-quoted string. */
function shellQuote(value: string): string {
  return `'${value.replace(/'/g, `'\\''`)}'`;
}

/** POSIX shell double-quoted string (escapes $, `, ", \, and newlines). */
function shellDoubleQuote(value: string): string {
  return `"${value.replace(/(["$`\\])/g, "\\$1").replace(/\n/g, "\\n").replace(/\r/g, "\\r")}"`;
}

/** PowerShell double-quoted string (escapes `, $, ", and newlines). */
function psDoubleQuote(value: string): string {
  return `"${value.replace(/([`$"])/g, "`$1").replace(/\n/g, "`n").replace(/\r/g, "`r")}"`;
}

/** .env value: bare when safe, double-quoted with escapes otherwise. */
function dotenvValue(value: string): string {
  if (/^[A-Za-z0-9_./:@%+-]*$/.test(value)) return value;
  return `"${value.replace(/(["\\$])/g, "\\$1").replace(/\n/g, "\\n").replace(/\r/g, "\\r")}"`;
}

/** Keep catalog text on one comment line. */
function commentText(value: string): string {
  return value.replace(/[\r\n]+/g, " ");
}

export function baseUrlFor(p: Provider): { url: string; notes: string[] } {
  const notes: string[] = [];
  const override = OPENAI_COMPAT_BASE[p.slug];
  if (override) {
    notes.push(override.note);
    return { url: override.url, notes };
  }
  let url = p.api_base_url;
  if (!p.has_base_url) {
    notes.push(`The catalog has no direct base URL for ${p.name} ("${p.api_base_url}"). Replace YOUR_BASE_URL with the endpoint from ${p.website || "the provider docs"}.`);
    url = "YOUR_BASE_URL";
  } else if (p.base_url_has_placeholders) {
    notes.push(`Fill in the placeholder in the base URL (${p.api_base_url}).`);
  }
  return { url: url.replace(/\/+$/, ""), notes };
}

function pickModel(p: Provider, model?: string): { model: string; notes: string[] } {
  const notes: string[] = [];
  if (model) {
    if (p.models.length && !p.models.includes(model)) {
      const close = p.models.find((m) => m.toLowerCase().includes(model.toLowerCase()));
      notes.push(
        close
          ? `"${model}" is not an exact model id in the catalog for ${p.slug}; closest listed id is "${close}".`
          : `"${model}" is not in the catalog's model list for ${p.slug}; double-check the id.`,
      );
    }
    return { model, notes };
  }
  // Prefer a real id from the model list (popular_models are sometimes display names).
  const fromList = p.popular_models.find((m) => p.models.includes(m) && !/\s/.test(m)) ?? p.models.find((m) => !/\s/.test(m));
  if (fromList) return { model: fromList, notes };
  const pop = p.popular_models[0];
  notes.push(`No model id in the catalog for ${p.slug}; replace YOUR_MODEL_ID.`);
  return { model: pop && !/\s/.test(pop) ? pop : "YOUR_MODEL_ID", notes };
}

export interface SnippetResult {
  provider: string;
  model: string;
  base_url: string;
  env_variable: string;
  openai_compatible: boolean;
  snippets: Partial<Record<SnippetLanguage | "python-anthropic", { install: string; code: string }>>;
  env: { dotenv: string; shell: string; powershell: string };
  notes: string[];
}

export function clientSnippets(p: Provider, opts: { model?: string; languages?: SnippetLanguage[]; prompt?: string } = {}): SnippetResult {
  const { url: base, notes: baseNotes } = baseUrlFor(p);
  const { model, notes: modelNotes } = pickModel(p, opts.model);
  const env = envVarFor(p);
  const needsKey = !!(p.env_variable && isValidEnvName(p.env_variable));
  // Prompt/model/base URL are emitted only through lit()/shellQuote() below,
  // so quotes, backticks, $() and newlines stay inside string literals.
  const prompt = opts.prompt ?? "Hello! Say hi in one sentence.";
  const langs = opts.languages?.length ? opts.languages : [...SNIPPET_LANGUAGES];
  const notes = [...baseNotes, ...modelNotes];
  if (p.env_variable && !needsKey) {
    notes.push(`The catalog env var for ${p.slug} is not a valid identifier and was ignored; snippets use ${env} instead.`);
  }
  if (!p.openai_compatible) {
    notes.push(
      `${p.name} is marked NOT OpenAI-compatible in the catalog (${p.notes || "native API"}). The OpenAI-style snippets below will only work through a compatibility layer or a gateway; prefer the provider's native SDK${LITELLM_PREFIX[p.slug] ? " or the LiteLLM snippet (native support)" : ""}.`,
    );
  }
  if (!needsKey) {
    notes.push(
      p.local
        ? `${p.name} runs locally and usually needs no API key; the snippets pass a dummy key.`
        : `No API key env var is listed for ${p.name}; set ${env} only if the provider requires one.`,
    );
  }
  if (p.env_variable && /AWS_|GOOGLE_APPLICATION_CREDENTIALS/.test(p.env_variable)) {
    notes.push(`${p.name} authenticates with cloud credentials (${p.env_variable}), not a plain bearer key. The LiteLLM snippet is the simplest path.`);
  }

  const keyPy = needsKey ? `os.environ[${lit(env)}]` : `os.environ.get(${lit(env)}, "not-needed")`;
  const keyJs = needsKey ? `process.env.${env}` : `process.env.${env} ?? "not-needed"`;
  const baseLit = lit(base);
  const modelLit = lit(model);
  const promptLit = lit(prompt);
  const s: SnippetResult["snippets"] = {};

  if (langs.includes("python-openai")) {
    s["python-openai"] = {
      install: "pip install openai",
      code: `import os
from openai import OpenAI

client = OpenAI(
    base_url=${baseLit},
    api_key=${keyPy},
)

resp = client.chat.completions.create(
    model=${modelLit},
    messages=[{"role": "user", "content": ${promptLit}}],
)
print(resp.choices[0].message.content)
`,
    };
  }
  if (langs.includes("node-openai")) {
    s["node-openai"] = {
      install: "npm install openai",
      code: `import OpenAI from "openai";

const client = new OpenAI({
  baseURL: ${baseLit},
  apiKey: ${keyJs},
});

const resp = await client.chat.completions.create({
  model: ${modelLit},
  messages: [{ role: "user", content: ${promptLit} }],
});
console.log(resp.choices[0].message.content);
`,
    };
  }
  if (langs.includes("curl")) {
    const auth =
      p.slug === "anthropic" && needsKey
        ? `  -H "x-api-key: $${env}" \\\n  -H "anthropic-version: 2023-06-01" \\\n`
        : needsKey
          ? `  -H "Authorization: Bearer $${env}" \\\n`
          : "";
    const path = p.slug === "anthropic" ? "/messages" : "/chat/completions";
    const body = JSON.stringify(
      p.slug === "anthropic"
        ? { model, max_tokens: 256, messages: [{ role: "user", content: prompt }] }
        : { model, messages: [{ role: "user", content: prompt }] },
    );
    s.curl = {
      install: "(curl is preinstalled on most systems)",
      code: `# List models (if supported)
curl -s ${shellQuote(`${base}/models`)}${needsKey ? (p.slug === "anthropic" ? ` -H "x-api-key: $${env}" -H "anthropic-version: 2023-06-01"` : ` -H "Authorization: Bearer $${env}"`) : ""}

# Chat
curl -s ${shellQuote(`${base}${path}`)} \\
${auth}  -H "Content-Type: application/json" \\
  -d ${shellQuote(body)}
`,
    };
  }
  if (langs.includes("langchain-python")) {
    s["langchain-python"] = {
      install: "pip install langchain-openai",
      code: `import os
from langchain_openai import ChatOpenAI

llm = ChatOpenAI(
    model=${modelLit},
    base_url=${baseLit},
    api_key=${keyPy},
)
print(llm.invoke(${promptLit}).content)
`,
    };
  }
  if (langs.includes("langchain-js")) {
    s["langchain-js"] = {
      install: "npm install @langchain/openai",
      code: `import { ChatOpenAI } from "@langchain/openai";

const llm = new ChatOpenAI({
  model: ${modelLit},
  apiKey: ${keyJs},
  configuration: { baseURL: ${baseLit} },
});
const res = await llm.invoke(${promptLit});
console.log(res.content);
`,
    };
  }
  if (langs.includes("vercel-ai-sdk")) {
    let id = p.slug.replace(/[^a-z0-9]+/gi, "_").replace(/^_+|_+$/g, "");
    if (!id || /^[0-9]/.test(id)) id = `provider_${id || "client"}`;
    s["vercel-ai-sdk"] = {
      install: "npm install ai @ai-sdk/openai-compatible",
      code: `import { createOpenAICompatible } from "@ai-sdk/openai-compatible";
import { generateText } from "ai";

const ${id} = createOpenAICompatible({
  name: ${lit(p.slug)},
  baseURL: ${baseLit},
  apiKey: ${keyJs},
});

const { text } = await generateText({
  model: ${id}(${modelLit}),
  prompt: ${promptLit},
});
console.log(text);
`,
    };
  }
  if (langs.includes("litellm")) {
    const prefix = LITELLM_PREFIX[p.slug];
    const code = prefix
      ? `# LiteLLM supports ${commentText(p.name)} natively (prefix "${prefix}/").
# Make sure ${env} is set in your environment.
from litellm import completion

resp = completion(
    model=${lit(`${prefix}/${model}`)},
    messages=[{"role": "user", "content": ${promptLit}}],
)
print(resp.choices[0].message.content)
`
      : `# Any OpenAI-compatible endpoint works through LiteLLM's "openai/" prefix.
import os
from litellm import completion

resp = completion(
    model=${lit(`openai/${model}`)},
    api_base=${baseLit},
    api_key=${keyPy},
    messages=[{"role": "user", "content": ${promptLit}}],
)
print(resp.choices[0].message.content)
`;
    s.litellm = { install: "pip install litellm", code };
  }
  if (p.slug === "anthropic" && (langs.includes("python-anthropic") || langs.includes("python-openai") || langs.includes("langchain-python"))) {
    s["python-anthropic"] = {
      install: "pip install anthropic",
      code: `import anthropic

client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
msg = client.messages.create(
    model=${modelLit},
    max_tokens=512,
    messages=[{"role": "user", "content": ${promptLit}}],
)
print(msg.content[0].text)
`,
    };
  }

  return {
    provider: p.slug,
    model,
    base_url: base,
    env_variable: env,
    openai_compatible: p.openai_compatible,
    snippets: s,
    env: envLines([p], { includeBaseUrl: true }),
    notes,
  };
}

export function envLines(providers: Provider[], opts: { includeBaseUrl?: boolean; placeholder?: string } = {}) {
  const ph = opts.placeholder ?? "";
  const dot: string[] = [];
  const sh: string[] = [];
  const ps: string[] = [];
  const seen = new Set<string>();
  for (const p of providers) {
    if (seen.has(p.slug)) continue;
    seen.add(p.slug);
    const env = envVarFor(p);
    const header = `# ${commentText(p.name)} (${commentText(p.slug)})${p.website ? ` — keys: ${commentText(p.website)}` : ""}`;
    dot.push(header);
    sh.push(header);
    ps.push(header);
    if (p.env_variable && isValidEnvName(p.env_variable)) {
      dot.push(`${env}=${dotenvValue(ph)}`);
      sh.push(`export ${env}=${shellDoubleQuote(ph)}`);
      ps.push(`$env:${env} = ${psDoubleQuote(ph)}`);
    } else {
      const msg = p.local ? "# runs locally; no API key needed" : "# no API key env var listed in the catalog";
      dot.push(msg);
      sh.push(msg);
      ps.push(msg);
    }
    if (opts.includeBaseUrl) {
      const { url } = baseUrlFor(p);
      const baseVar = `${env.replace(/_(API_KEY|API_TOKEN|TOKEN|KEY)$/, "")}_BASE_URL`;
      dot.push(`${baseVar}=${dotenvValue(url)}`);
      sh.push(`export ${baseVar}=${shellDoubleQuote(url)}`);
      ps.push(`$env:${baseVar} = ${psDoubleQuote(url)}`);
    }
    dot.push("");
    sh.push("");
    ps.push("");
  }
  return { dotenv: dot.join("\n").trimEnd() + "\n", shell: sh.join("\n").trimEnd() + "\n", powershell: ps.join("\n").trimEnd() + "\n" };
}
