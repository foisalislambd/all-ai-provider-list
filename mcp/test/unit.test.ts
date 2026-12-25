import { describe, expect, it, beforeAll } from "vitest";
import { readFileSync } from "node:fs";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { Catalog } from "../src/catalog.js";
import { CatalogStore, defaultSnapshotDir, parseRaw } from "../src/data.js";
import { clientSnippets, envLines, envVarFor } from "../src/snippets.js";
import { recommend } from "../src/recommend.js";
import { checkEndpoint } from "../src/endpoint.js";
import { clientConfig, CLIENTS } from "../src/clients.js";
import { VERSION } from "../src/version.js";

let catalog: Catalog;

beforeAll(async () => {
  const store = new CatalogStore({ offline: true, cacheDir: null });
  catalog = await store.get();
});

describe("snapshot loading", () => {
  it("loads the bundled snapshot offline", () => {
    expect(catalog.meta.source).toBe("snapshot");
    expect(catalog.providers.length).toBeGreaterThan(700);
    expect(catalog.meta.unique_model_ids).toBeGreaterThan(1000);
  });

  it("keeps catalog id order and unique slugs", () => {
    const ids = catalog.providers.map((p) => p.id);
    expect([...ids].sort((a, b) => a - b)).toEqual(ids);
    expect(new Set(catalog.providers.map((p) => p.slug)).size).toBe(catalog.providers.length);
  });

  it("falls back to the snapshot when the remote URL fails", async () => {
    const store = new CatalogStore({ offline: false, dataUrl: "http://127.0.0.1:9/nope", cacheDir: null, fetchTimeoutMs: 1000 });
    const c = await store.get();
    expect(c.meta.source).toBe("snapshot");
    expect(c.meta.warnings.join(" ")).toMatch(/remote fetch failed/);
  });

  it("reads a local data dir override", async () => {
    const store = new CatalogStore({ dataDir: defaultSnapshotDir() });
    const c = await store.get();
    expect(c.meta.source).toBe("local");
  });

  it("uses the disk cache after a successful load", async () => {
    // Serve the snapshot over a local HTTP server to simulate raw.githubusercontent.com
    const http = await import("node:http");
    const dir = defaultSnapshotDir();
    const srv = http.createServer((req, res) => {
      try {
        res.end(readFileSync(join(dir, (req.url ?? "/").slice(1))));
      } catch {
        res.statusCode = 404;
        res.end();
      }
    });
    await new Promise<void>((r) => srv.listen(0, "127.0.0.1", () => r()));
    const port = (srv.address() as { port: number }).port;
    const cacheDir = mkdtempSync(join(tmpdir(), "llmmcp-"));
    const a = await new CatalogStore({ offline: false, dataUrl: `http://127.0.0.1:${port}`, cacheDir }).get();
    expect(a.meta.source).toBe("remote");
    srv.close();
    const b = await new CatalogStore({ offline: false, dataUrl: `http://127.0.0.1:${port}`, cacheDir }).get();
    expect(b.meta.source).toBe("disk-cache");
    expect(b.providers.length).toBe(a.providers.length);
  });
});

describe("resolve and search", () => {
  it("resolves slug, alias, name, and domain", () => {
    expect(catalog.resolve("groq")?.slug).toBe("groq");
    expect(catalog.resolve("claude")?.slug).toBe("anthropic");
    expect(catalog.resolve("OpenRouter")?.slug).toBe("openrouter");
    expect(catalog.resolve("openrouter.ai")?.slug).toBe("openrouter");
    expect(catalog.resolve("https://api.groq.com/openai/v1")?.slug).toBe("groq");
  });

  it("ranks the exact match first and tolerates typos", () => {
    expect(catalog.search("groq")[0].provider.slug).toBe("groq");
    expect(catalog.search("opnerouter")[0].provider.slug).toBe("openrouter");
    expect(catalog.search("anthropic")[0].provider.slug).toBe("anthropic");
  });

  it("searches descriptions and applies filters", () => {
    const local = catalog.search("", { category: "Local" }, 100);
    expect(local.length).toBeGreaterThan(10);
    expect(local.every((h) => h.provider.category === "Local")).toBe(true);
    const eu = catalog.search("", { region: "eu" }, 100).map((h) => h.provider.slug);
    expect(eu).toContain("mistral");
    const oa = catalog.search("gateway", { openai_compatible: false }, 50);
    expect(oa.every((h) => !h.provider.openai_compatible)).toBe(true);
    expect(catalog.search("", { category: "router" }, 5).every((h) => h.provider.category === "Gateway")).toBe(true);
  });

  it("finds providers serving a model", () => {
    const hits = catalog.searchModels("llama-3.3-70b");
    expect(hits.length).toBeGreaterThan(0);
    expect(hits.flatMap((h) => h.providers.map((p) => p.slug))).toContain("groq");
    expect(catalog.searchModels("kimi").length).toBeGreaterThan(0);
    const exact = catalog.searchModels("llama-3.3-70b-versatile", { exact: true });
    expect(exact.every((h) => h.model.toLowerCase().endsWith("llama-3.3-70b-versatile"))).toBe(true);
  });

  it("categories add up to the total", () => {
    const cats = catalog.categories();
    expect(cats.reduce((n, c) => n + c.count, 0)).toBe(catalog.providers.length);
  });

  it("stats are consistent", () => {
    const s = catalog.stats();
    expect(s.providers).toBe(catalog.providers.length);
    expect(s.openai_compatible).toBeLessThanOrEqual(s.providers);
  });
});

describe("snippets and env", () => {
  it("builds runnable OpenAI-compatible snippets", () => {
    const r = clientSnippets(catalog.resolve("groq")!, { model: "llama-3.3-70b-versatile" });
    expect(Object.keys(r.snippets)).toEqual(
      expect.arrayContaining(["python-openai", "node-openai", "curl", "langchain-python", "langchain-js", "vercel-ai-sdk", "litellm"]),
    );
    expect(r.snippets["python-openai"]!.code).toContain('base_url="https://api.groq.com/openai/v1"');
    expect(r.snippets["python-openai"]!.code).toContain('os.environ["GROQ_API_KEY"]');
    expect(r.snippets.litellm!.code).toContain('model="groq/llama-3.3-70b-versatile"');
    expect(r.notes).toEqual([]);
  });

  it("warns for non-OpenAI-compatible and local providers", () => {
    const a = clientSnippets(catalog.resolve("anthropic")!);
    expect(a.notes.join(" ")).toMatch(/NOT OpenAI-compatible/);
    expect(a.snippets["python-anthropic"]).toBeDefined();
    const o = clientSnippets(catalog.resolve("ollama")!);
    expect(o.snippets["python-openai"]!.code).toContain("not-needed");
  });

  it("uses a generic litellm route for unknown providers", () => {
    const r = clientSnippets(catalog.resolve("302-ai")!, { languages: ["litellm"] });
    expect(Object.keys(r.snippets)).toEqual(["litellm"]);
    expect(r.snippets.litellm!.code).toContain('api_base="https://api.302.ai/v1"');
  });

  it("emits env lines", () => {
    const e = envLines([catalog.resolve("groq")!, catalog.resolve("ollama")!], { includeBaseUrl: true });
    expect(e.dotenv).toContain("GROQ_API_KEY=");
    expect(e.dotenv).toContain("GROQ_BASE_URL=https://api.groq.com/openai/v1");
    expect(e.shell).toContain('export GROQ_API_KEY=""');
    expect(e.powershell).toContain('$env:GROQ_API_KEY = ""');
  });
});

describe("recommend", () => {
  it("handles gateway / local / region / model needs", () => {
    const gw = recommend(catalog, { need: "openai-compatible gateway" });
    expect(gw.recommendations.length).toBeGreaterThan(3);
    expect(gw.recommendations.every((r) => ["Gateway", "Aggregator"].includes(r.category) && r.openai_compatible)).toBe(true);
    expect(gw.recommendations.map((r) => r.slug)).toContain("openrouter");

    const local = recommend(catalog, { need: "run models locally offline" });
    expect(local.recommendations[0].category).toBe("Local");

    const eu = recommend(catalog, { need: "chat API in region EU" });
    expect(eu.interpreted_needs.region).toBe("EU");
    expect(eu.recommendations.length).toBeGreaterThan(0);

    const m = recommend(catalog, { need: "cheap fast llama-3.3-70b" });
    expect(m.interpreted_needs.model).toBe("llama-3.3-70b");
    expect(m.recommendations.map((r) => r.slug)).toContain("groq");

    const img = recommend(catalog, { need: "image generation" });
    expect(img.recommendations[0].category).toBe("Image / Video");

    const kimi = recommend(catalog, { need: "where can I use kimi" });
    expect(kimi.interpreted_needs.model).toBe("kimi");
  });
});

describe("check_endpoint", () => {
  it("never leaks the key and sends it as a bearer token", async () => {
    const prevGroqKey = process.env.GROQ_API_KEY;
    process.env.GROQ_API_KEY = "sk-test-SECRET-1234567890";
    let seen: Record<string, string> = {};
    const fakeFetch = (async (_url: string, init: { headers: Record<string, string> }) => {
      seen = init.headers;
      return new Response(JSON.stringify({ error: "bad key sk-test-SECRET-1234567890" }), { status: 500 });
    }) as unknown as typeof fetch;
    const r = await checkEndpoint(catalog.resolve("groq")!, { keyEnv: "GROQ_API_KEY", fetchImpl: fakeFetch });
    expect(seen.authorization).toBe("Bearer sk-test-SECRET-1234567890");
    expect(JSON.stringify(r)).not.toContain("SECRET");
    expect(r.key_present).toBe(true);
    if (prevGroqKey === undefined) delete process.env.GROQ_API_KEY; else process.env.GROQ_API_KEY = prevGroqKey;
  });

  it("parses model lists and reports timeouts", async () => {
    const okFetch = (async () => new Response(JSON.stringify({ data: [{ id: "a" }, { id: "b" }] }), { status: 200 })) as unknown as typeof fetch;
    const r = await checkEndpoint(catalog.resolve("groq")!, { useKey: false, fetchImpl: okFetch });
    expect(r.ok).toBe(true);
    expect(r.model_count).toBe(2);
    const slow = ((_u: string, init: { signal: AbortSignal }) =>
      new Promise((_, rej) => init.signal.addEventListener("abort", () => rej(Object.assign(new Error("aborted"), { name: "AbortError" }))))) as unknown as typeof fetch;
    const t = await checkEndpoint(catalog.resolve("groq")!, { useKey: false, timeoutMs: 500, fetchImpl: slow });
    expect(t.error).toMatch(/Timed out/);
  });

  it("refuses placeholder base URLs", async () => {
    const p = catalog.providers.find((x) => x.base_url_has_placeholders || !x.has_base_url)!;
    const r = await checkEndpoint(p, { fetchImpl: (() => { throw new Error("should not fetch"); }) as unknown as typeof fetch });
    expect(r.ok).toBe(false);
    expect(r.error).toMatch(/No callable base URL/);
  });
});

describe("package", () => {
  it("version matches package.json", () => {
    const pkg = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8"));
    expect(VERSION).toBe(pkg.version);
  });

  it("prints a config for every client", () => {
    for (const c of CLIENTS) expect(clientConfig(c)).toContain("ai-providers");
    expect(clientConfig("cursor")).toContain('"mcpServers"');
    expect(clientConfig("vscode")).toContain('"servers"');
    expect(clientConfig("codex")).toContain("[mcp_servers.ai-providers]");
    expect(clientConfig("nope")).toBeNull();
  });
});

describe("audit fixes: check_endpoint key_env", () => {
  it("rejects key_env naming any variable other than the provider's own", async () => {
    process.env.AWS_SECRET_ACCESS_KEY = "should-never-be-sent";
    let fetched = false;
    const fakeFetch = (async () => {
      fetched = true;
      return new Response("{}", { status: 200 });
    }) as unknown as typeof fetch;
    await expect(
      checkEndpoint(catalog.resolve("groq")!, { keyEnv: "AWS_SECRET_ACCESS_KEY", fetchImpl: fakeFetch }),
    ).rejects.toThrow(/must be the provider's own env var \(GROQ_API_KEY/);
    expect(fetched).toBe(false);
    delete process.env.AWS_SECRET_ACCESS_KEY;
  });

  it("sends no key for a provider with no catalog env var, and rejects key_env", async () => {
    const noKey = catalog.providers.find((p) => !p.env_variable && p.has_base_url && !p.base_url_has_placeholders)!;
    let seen: Record<string, string> = {};
    const fakeFetch = (async (_url: string, init: { headers: Record<string, string> }) => {
      seen = init.headers;
      return new Response(JSON.stringify({ data: [] }), { status: 200 });
    }) as unknown as typeof fetch;
    const r = await checkEndpoint(noKey, { fetchImpl: fakeFetch });
    expect(seen.authorization).toBeUndefined();
    expect(r.key_env_var).toBeNull();
    await expect(checkEndpoint(noKey, { keyEnv: "HOME", fetchImpl: fakeFetch })).rejects.toThrow(/no API key env var/);
  });

  it("redacts the key from sample models and redirect locations, and caps the body", async () => {
    const prev = process.env.GROQ_API_KEY;
    process.env.GROQ_API_KEY = "sk-test-SECRET-1234567890";
    try {
      const groq = catalog.resolve("groq")!;
      const sampleFetch = (async () =>
        new Response(JSON.stringify({ data: [{ id: "sk-test-SECRET-1234567890" }] }), { status: 200 })) as unknown as typeof fetch;
      const r1 = await checkEndpoint(groq, { fetchImpl: sampleFetch });
      expect(JSON.stringify(r1)).not.toContain("SECRET");

      const redirectFetch = (async () =>
        new Response("", { status: 302, headers: { location: "https://x.example/?k=sk-test-SECRET-1234567890" } })) as unknown as typeof fetch;
      const r2 = await checkEndpoint(groq, { fetchImpl: redirectFetch });
      expect(JSON.stringify(r2)).not.toContain("SECRET");
      expect(r2.hint).toContain("***");

      const bigFetch = (async () =>
        new Response("x".repeat(3_000_000), { status: 200 })) as unknown as typeof fetch;
      const r3 = await checkEndpoint(groq, { useKey: false, fetchImpl: bigFetch });
      expect(r3.ok).toBe(true);
      expect(r3.hint).toMatch(/not JSON/);
    } finally {
      if (prev === undefined) delete process.env.GROQ_API_KEY;
      else process.env.GROQ_API_KEY = prev;
    }
  });
});

describe("audit fixes: snippet injection", () => {
  it("escapes malicious prompt/model/base URL and derives a valid env name", () => {
    const evil = {
      ...catalog.resolve("groq")!,
      slug: "9router",
      name: "Evil\nProvider",
      env_variable: 'BAD"; rm -rf / #',
      api_base_url: 'https://example.com/v1";evil()//',
      has_base_url: true,
      base_url_has_placeholders: false,
      models: [],
      popular_models: [],
    };
    expect(envVarFor(evil)).toBe("PROVIDER_9ROUTER_API_KEY");
    const r = clientSnippets(evil, {
      model: 'm";\nevil()',
      prompt: "hi'; $(rm -rf /)\nnext \"line\"",
    });
    expect(r.env_variable).toBe("PROVIDER_9ROUTER_API_KEY");
    const py = r.snippets["python-openai"]!.code;
    expect(py).toContain('os.environ.get("PROVIDER_9ROUTER_API_KEY", "not-needed")');
    expect(py).not.toContain('\nevil()');
    expect(py).toContain('\\n'); // newline is escaped inside the literal
    const js = r.snippets["node-openai"]!.code;
    expect(js).toContain("process.env.PROVIDER_9ROUTER_API_KEY");
    expect(js).not.toContain('\nevil()');
    const curl = r.snippets.curl!.code;
    expect(curl).toContain("'\\''"); // single quote in the JSON body is shell-escaped
    expect(curl).not.toContain("$(rm -rf /)\nnext"); // no raw breakout line
    for (const snippet of Object.values(r.snippets)) {
      expect(snippet!.code).not.toContain('BAD"; rm');
    }
    expect(r.env.shell).not.toContain('BAD"; rm');
    expect(r.env.shell.split("\n")[0]).toContain("Evil Provider"); // header stays one line
  });

  it("only includes the Anthropic python snippet for Python languages", () => {
    const anthropic = catalog.resolve("anthropic")!;
    const curlOnly = clientSnippets(anthropic, { languages: ["curl"] });
    expect(curlOnly.snippets["python-anthropic"]).toBeUndefined();
    expect(curlOnly.snippets.curl!.code).toContain("anthropic-version: 2023-06-01");
    const py = clientSnippets(anthropic, { languages: ["python-anthropic"] });
    expect(Object.keys(py.snippets)).toEqual(["python-anthropic"]);
  });

  it("dedupes providers in env lines and quotes placeholders", () => {
    const groq = catalog.resolve("groq")!;
    const e = envLines([groq, groq], { placeholder: 'a"; $(evil)' });
    expect(e.dotenv.match(/GROQ_API_KEY=/g)).toHaveLength(1);
    expect(e.shell).toContain('export GROQ_API_KEY="a\\"; \\$(evil)"');
  });
});

describe("audit fixes: malformed catalog", () => {
  it("coerces bad fields and skips unusable entries", () => {
    const raw = parseRaw(
      [
        { id: "x", name: "Good", slug: "good", aliases: "nope", popular_models: [1, "m1", null], category: 42, env_variable: 7, openai_compatible: "yes", website: null },
        { name: "", slug: "noname" },
        "garbage",
        null,
        { name: "Also Good", slug: "also-good", aliases: ["ag", 3], category: "Gateway", openai_compatible: true },
      ],
      { providers: { good: ["a", 2, "b"], bad: "nope" } },
      { updated_at: 5, providers: { good: { models: ["x", null, "y"], source: 9 }, junk: "no" } },
    );
    expect(raw.providers.map((p) => p.slug)).toEqual(["good", "also-good"]);
    expect(raw.providers[0].aliases).toEqual([]);
    expect(raw.providers[0].popular_models).toEqual(["m1"]);
    expect(raw.providers[0].category).toBe("Specialized");
    expect(raw.providers[0].env_variable).toBeNull();
    expect(raw.providers[0].openai_compatible).toBe(false);
    expect(raw.staticModels).toEqual({ good: ["a", "b"], bad: [] });
    expect(raw.liveModels.good.models).toEqual(["x", "y"]);
    expect(raw.liveModels.junk).toBeUndefined();
    expect(raw.modelsUpdatedAt).toBeNull();
    const cat = new Catalog(raw, { source: "remote", origin: "test", loaded_at: "", warnings: [] });
    expect(cat.resolve("ag")?.slug).toBe("also-good");
    expect(cat.resolve("good")?.models).toEqual(expect.arrayContaining(["x", "a", "m1"]));
  });

  it("throws when no provider entry is usable (so the snapshot fallback engages)", () => {
    expect(() => parseRaw([{ name: 1 }], null, null)).toThrow(/no usable/);
    expect(() => parseRaw("nope", null, null)).toThrow(/must be a JSON array/);
  });

  it("rejects an invalid ttl", () => {
    expect(() => new CatalogStore({ ttlSeconds: -1 })).toThrow(/ttlSeconds/);
    expect(() => new CatalogStore({ ttlSeconds: Number.NaN })).toThrow(/ttlSeconds/);
  });
});

describe("audit fixes: catalog/recommend", () => {
  function tinyCatalog() {
    const mk = (id: number, slug: string, extra: Record<string, unknown> = {}) => ({
      id, name: slug, slug, category: "Gateway", website: "", api_base_url: "https://example.com/v1",
      popular_models: [], env_variable: null, openai_compatible: true, notes: "", ...extra,
    });
    return new Catalog(
      parseRaw(
        [
          mk(1, "cafe-provider", { name: "Café" }),
          mk(2, "other", { name: "Other", aliases: ["cafe"] }),
          mk(3, "paid", { name: "Paid", notes: "paid only", env_variable: "PAID_API_KEY" }),
          mk(4, "freebie", { name: "Freebie", notes: "free tier available" }),
        ],
        null,
        null,
      ),
      { source: "local", origin: "test", loaded_at: "", warnings: [] },
    );
  }

  it("exact alias wins over a squashed non-ASCII name", () => {
    const cat = tinyCatalog();
    expect(cat.resolve("cafe")?.slug).toBe("other");
    expect(cat.resolve("café")?.slug).toBe("cafe-provider");
  });

  it("explicit false filters actually filter in recommend", () => {
    const cat = tinyCatalog();
    const noFree = recommend(cat, { need: "gateway", free_tier: false });
    expect(noFree.recommendations.map((r) => r.slug)).not.toContain("freebie");
    const needsKey = recommend(cat, { need: "gateway", no_key: false });
    expect(needsKey.recommendations.map((r) => r.slug)).toEqual(["paid"]);
    const notOa = recommend(catalog, { need: "gateway", openai_compatible: false });
    expect(notOa.recommendations.every((r) => !r.openai_compatible)).toBe(true);
  });

  it("serves_model is not truncated to the first 50 model hits", () => {
    const providers = Array.from({ length: 80 }, (_, i) => ({
      id: i + 1, name: `P${i}`, slug: `p${i}`, category: "Gateway", website: "",
      api_base_url: "https://example.com/v1", popular_models: [`shared-model-${String(i).padStart(3, "0")}`],
      env_variable: null, openai_compatible: true, notes: "",
    }));
    const cat = new Catalog(parseRaw(providers, null, null), { source: "local", origin: "test", loaded_at: "", warnings: [] });
    const hits = cat.filter(cat.providers, { serves_model: "shared-model" });
    expect(hits).toHaveLength(80);
  });
});
