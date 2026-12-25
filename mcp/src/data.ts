import { mkdir, readFile, rename, rm, writeFile } from "node:fs/promises";
import { createHash, randomUUID } from "node:crypto";
import { existsSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { Catalog } from "./catalog.js";
import type { CatalogSource, LiveModelsEntry, RawProvider } from "./types.js";

export const DEFAULT_DATA_URL =
  "https://raw.githubusercontent.com/foisalislambd/all-ai-provider-list/main/data";

const FILES = {
  providers: "providers.json",
  static: "static_models.json",
  models: "models.json",
} as const;

export interface RawData {
  providers: RawProvider[];
  staticModels: Record<string, string[]>;
  liveModels: Record<string, LiveModelsEntry>;
  modelsUpdatedAt: string | null;
}

export interface LoaderOptions {
  dataUrl?: string;
  dataDir?: string;
  offline?: boolean;
  ttlSeconds?: number;
  cacheDir?: string | null;
  fetchTimeoutMs?: number;
  snapshotDir?: string;
}

function envNumber(name: string, fallback: number): number {
  const v = process.env[name];
  if (v === undefined || v === "") return fallback;
  const n = Number(v);
  return Number.isFinite(n) && n >= 0 ? n : fallback;
}

function envBool(name: string): boolean {
  const v = (process.env[name] || "").toLowerCase();
  return v === "1" || v === "true" || v === "yes";
}

export function optionsFromEnv(overrides: LoaderOptions = {}): Required<Omit<LoaderOptions, "dataDir" | "cacheDir">> & {
  dataDir?: string;
  cacheDir: string | null;
} {
  const cacheEnv = process.env.LLM_PROVIDERS_CACHE_DIR;
  const disableDisk = cacheEnv === "" || cacheEnv === "0" || cacheEnv === "off";
  const defaultCache = join(
    process.env.XDG_CACHE_HOME || (homedir() ? join(homedir(), ".cache") : tmpdir()),
    "all-ai-provider-list-mcp",
  );
  const ttlSeconds = overrides.ttlSeconds ?? envNumber("LLM_PROVIDERS_CACHE_TTL", 3600);
  if (!Number.isFinite(ttlSeconds) || ttlSeconds < 0) {
    throw new RangeError(`ttlSeconds must be a finite number >= 0 (0 disables caching), got ${overrides.ttlSeconds}`);
  }
  return {
    dataUrl: overrides.dataUrl ?? process.env.LLM_PROVIDERS_DATA_URL ?? DEFAULT_DATA_URL,
    dataDir: overrides.dataDir ?? (process.env.LLM_PROVIDERS_DATA_DIR || undefined),
    offline: overrides.offline ?? envBool("LLM_PROVIDERS_OFFLINE"),
    ttlSeconds,
    cacheDir:
      overrides.cacheDir !== undefined ? overrides.cacheDir : disableDisk ? null : cacheEnv || defaultCache,
    fetchTimeoutMs: overrides.fetchTimeoutMs ?? envNumber("LLM_PROVIDERS_FETCH_TIMEOUT_MS", 10000),
    snapshotDir: overrides.snapshotDir ?? defaultSnapshotDir(),
  };
}

export function defaultSnapshotDir(): string {
  const here = dirname(fileURLToPath(import.meta.url));
  // dist/ or src/ -> package root/snapshot
  const pkgSnapshot = resolve(here, "..", "snapshot");
  if (existsSync(join(pkgSnapshot, FILES.providers))) return pkgSnapshot;
  // Running from the repo without a build: use ../data directly.
  return resolve(here, "..", "..", "data");
}

function stringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((v): v is string => typeof v === "string");
}

function optString(value: unknown): string | undefined {
  return typeof value === "string" ? value : undefined;
}

/**
 * Validate/coerce untrusted catalog JSON (remote, disk cache, or local dir).
 * Malformed fields are coerced to safe defaults instead of crashing later in
 * Catalog construction: non-string-array aliases/popular_models/models become
 * [], a missing category becomes "Specialized", and entries without a usable
 * name/slug are skipped (logged to stderr). Throws only when there is no
 * usable provider list at all, so callers can fall back to the snapshot.
 */
export function parseRaw(providersJson: unknown, staticJson: unknown, modelsJson: unknown): RawData {
  if (!Array.isArray(providersJson)) throw new Error("providers.json must be a JSON array");
  const providers: RawProvider[] = [];
  let skipped = 0;
  providersJson.forEach((entry, i) => {
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
      skipped++;
      return;
    }
    const p = entry as Record<string, unknown>;
    const name = typeof p.name === "string" ? p.name.trim() : "";
    const slug = typeof p.slug === "string" ? p.slug.trim() : "";
    if (!name || !slug) {
      skipped++;
      return;
    }
    providers.push({
      id: typeof p.id === "number" && Number.isFinite(p.id) ? p.id : i + 1,
      name,
      slug,
      aliases: stringArray(p.aliases),
      category: typeof p.category === "string" && p.category.trim() ? p.category : "Specialized",
      website: optString(p.website) ?? "",
      api_base_url: optString(p.api_base_url) ?? "",
      popular_models: stringArray(p.popular_models),
      env_variable: typeof p.env_variable === "string" && p.env_variable ? p.env_variable : null,
      openai_compatible: p.openai_compatible === true,
      notes: optString(p.notes) ?? "",
    });
  });
  if (skipped) process.stderr.write(`all-ai-provider-list-mcp: skipped ${skipped} malformed provider entr${skipped === 1 ? "y" : "ies"} in catalog\n`);
  if (!providers.length) throw new Error("providers.json has no usable provider entries");

  const staticModels: Record<string, string[]> = {};
  if (staticJson && typeof staticJson === "object" && !Array.isArray(staticJson)) {
    const s = (staticJson as { providers?: unknown }).providers ?? staticJson;
    if (s && typeof s === "object" && !Array.isArray(s)) {
      for (const [slug, models] of Object.entries(s as Record<string, unknown>)) {
        staticModels[slug] = stringArray(models);
      }
    }
  }
  const liveModels: Record<string, LiveModelsEntry> = {};
  let modelsUpdatedAt: string | null = null;
  if (modelsJson && typeof modelsJson === "object" && !Array.isArray(modelsJson)) {
    const m = modelsJson as { providers?: unknown; updated_at?: unknown };
    if (m.providers && typeof m.providers === "object" && !Array.isArray(m.providers)) {
      for (const [slug, entry] of Object.entries(m.providers as Record<string, unknown>)) {
        if (!entry || typeof entry !== "object" || Array.isArray(entry)) continue;
        const e = entry as Record<string, unknown>;
        liveModels[slug] = {
          provider_id: typeof e.provider_id === "number" && Number.isFinite(e.provider_id) ? e.provider_id : undefined,
          provider_name: optString(e.provider_name),
          category: optString(e.category),
          api_base_url: optString(e.api_base_url),
          models_endpoint: optString(e.models_endpoint),
          count: typeof e.count === "number" && Number.isFinite(e.count) ? e.count : undefined,
          source: optString(e.source),
          updated_at: optString(e.updated_at),
          models: stringArray(e.models),
        };
      }
    }
    if (typeof m.updated_at === "string") modelsUpdatedAt = m.updated_at;
  }
  return { providers, staticModels, liveModels, modelsUpdatedAt };
}

async function readJsonFile(path: string): Promise<unknown | undefined> {
  try {
    return JSON.parse(await readFile(path, "utf8"));
  } catch {
    return undefined;
  }
}

async function readDir(dir: string): Promise<RawData> {
  const providers = await readJsonFile(join(dir, FILES.providers));
  if (providers === undefined) throw new Error(`cannot read ${join(dir, FILES.providers)}`);
  const staticJson = await readJsonFile(join(dir, FILES.static));
  const modelsJson = await readJsonFile(join(dir, FILES.models));
  return parseRaw(providers, staticJson, modelsJson);
}

/** Hard cap per downloaded catalog file; the real files are well under this. */
export const MAX_CATALOG_FILE_BYTES = 10 * 1024 * 1024;

async function fetchJson(url: string, timeoutMs: number, required: boolean): Promise<unknown | undefined> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(url, {
      signal: ctrl.signal,
      headers: { "user-agent": "all-ai-provider-list-mcp", accept: "application/json" },
    });
    if (!res.ok) throw new Error(`HTTP ${res.status} for ${url}`);
    const declared = Number(res.headers.get("content-length"));
    if (Number.isFinite(declared) && declared > MAX_CATALOG_FILE_BYTES) {
      throw new Error(`catalog file too large (${declared} bytes > ${MAX_CATALOG_FILE_BYTES}) for ${url}`);
    }
    if (!res.body) {
      const text = await res.text();
      if (Buffer.byteLength(text) > MAX_CATALOG_FILE_BYTES) throw new Error(`catalog file too large for ${url}`);
      return JSON.parse(text) as unknown;
    }
    const reader = res.body.getReader();
    const chunks: Uint8Array[] = [];
    let total = 0;
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        if (!value) continue;
        total += value.byteLength;
        if (total > MAX_CATALOG_FILE_BYTES) {
          await reader.cancel().catch(() => {});
          throw new Error(`catalog file too large (> ${MAX_CATALOG_FILE_BYTES} bytes) for ${url}`);
        }
        chunks.push(value);
      }
    } finally {
      reader.releaseLock();
    }
    return JSON.parse(Buffer.concat(chunks).toString("utf8")) as unknown;
  } catch (err) {
    if (required) throw err instanceof Error ? err : new Error(String(err));
    return undefined;
  } finally {
    clearTimeout(timer);
  }
}

export interface LoadResult {
  data: RawData;
  source: CatalogSource;
  origin: string;
  warnings: string[];
}

/**
 * Loads the catalog with layered fallbacks and caching:
 * local dir (if set) → memory (fresh) → disk cache (fresh) → remote → disk cache (stale) → bundled snapshot.
 */
export class CatalogStore {
  readonly opts: ReturnType<typeof optionsFromEnv>;
  private current: Catalog | null = null;
  private loadedAtMs = 0;
  private inflight: Promise<Catalog> | null = null;

  constructor(options: LoaderOptions = {}) {
    this.opts = optionsFromEnv(options);
  }

  /** The currently loaded catalog, if any (no loading). */
  peek(): Catalog | null {
    return this.current;
  }

  private isFresh(): boolean {
    if (!this.current) return false;
    if (this.current.meta.source === "snapshot" && !this.opts.offline) {
      // Snapshot was a fallback; retry remote after a short back-off.
      return Date.now() - this.loadedAtMs < Math.min(this.opts.ttlSeconds, 300) * 1000;
    }
    return Date.now() - this.loadedAtMs < this.opts.ttlSeconds * 1000;
  }

  async get(): Promise<Catalog> {
    if (this.current && this.isFresh()) return this.current;
    return this.refresh(false);
  }

  async refresh(force: boolean): Promise<Catalog> {
    if (this.inflight) return this.inflight;
    this.inflight = (async () => {
      try {
        let res = await this.load(force);
        let cat: Catalog;
        try {
          cat = new Catalog(res.data, {
            source: res.source,
            origin: res.origin,
            loaded_at: new Date().toISOString(),
            warnings: res.warnings,
          });
        } catch (buildErr) {
          if (res.source === "snapshot") throw buildErr;
          // A catalog that parses but cannot be built must not take the
          // server down: fall back to the bundled snapshot.
          const warnings = [...res.warnings, `catalog from ${res.source} failed to build (${(buildErr as Error).message}); using bundled snapshot`];
          res = { data: await readDir(this.opts.snapshotDir), source: "snapshot", origin: this.opts.snapshotDir, warnings };
          cat = new Catalog(res.data, {
            source: res.source,
            origin: res.origin,
            loaded_at: new Date().toISOString(),
            warnings: res.warnings,
          });
        }
        this.current = cat;
        this.loadedAtMs = Date.now();
        return cat;
      } catch (err) {
        if (this.current) {
          this.current.meta.warnings.push(`refresh failed: ${(err as Error).message}`);
          this.loadedAtMs = Date.now();
          return this.current;
        }
        throw err;
      } finally {
        this.inflight = null;
      }
    })();
    return this.inflight;
  }

  private async load(force: boolean): Promise<LoadResult> {
    const warnings: string[] = [];
    const o = this.opts;

    if (o.dataDir) {
      const dir = resolve(o.dataDir);
      return { data: await readDir(dir), source: "local", origin: dir, warnings };
    }

    if (!o.offline) {
      // Fresh disk cache avoids a network round-trip on every process start.
      if (!force && o.cacheDir) {
        const cached = await this.readDiskCache(true);
        if (cached) return { data: cached, source: "disk-cache", origin: o.cacheDir, warnings };
      }
      try {
        const base = o.dataUrl.replace(/\/+$/, "");
        const [p, s, m] = await Promise.all([
          fetchJson(`${base}/${FILES.providers}`, o.fetchTimeoutMs, true),
          fetchJson(`${base}/${FILES.static}`, o.fetchTimeoutMs, false),
          fetchJson(`${base}/${FILES.models}`, o.fetchTimeoutMs, false),
        ]);
        const data = parseRaw(p, s, m);
        if (s === undefined) warnings.push("static_models.json could not be fetched");
        if (m === undefined) warnings.push("models.json could not be fetched");
        await this.writeDiskCache(p, s, m).catch((e) => warnings.push(`disk cache write failed: ${(e as Error).message}`));
        return { data, source: "remote", origin: base, warnings };
      } catch (err) {
        warnings.push(`remote fetch failed: ${(err as Error).message}`);
      }
      if (o.cacheDir) {
        const cached = await this.readDiskCache(false);
        if (cached) return { data: cached, source: "disk-cache", origin: o.cacheDir, warnings };
      }
    }

    const data = await readDir(o.snapshotDir);
    return { data, source: "snapshot", origin: o.snapshotDir, warnings };
  }

  /**
   * Disk cache is trusted only as a complete, verified set: meta.json must
   * exist, its data_url must match the configured URL, and every file's
   * SHA-256 must match the hash recorded when the set was written. A missing
   * meta, a different origin, or a half-updated set (new providers.json next
   * to stale model files) is a cache miss. TTL 0 disables the cache entirely.
   */
  private async readDiskCache(requireFresh: boolean): Promise<RawData | null> {
    const dir = this.opts.cacheDir;
    if (!dir || this.opts.ttlSeconds === 0) return null;
    try {
      const meta = (await readJsonFile(join(dir, "meta.json"))) as
        | { data_url?: unknown; fetched_at?: unknown; files?: Record<string, unknown> }
        | undefined;
      if (!meta || meta.data_url !== this.opts.dataUrl || !meta.files || typeof meta.files !== "object") return null;
      const fetchedAt = typeof meta.fetched_at === "string" ? Date.parse(meta.fetched_at) : NaN;
      if (!Number.isFinite(fetchedAt)) return null;
      if (requireFresh && Date.now() - fetchedAt > this.opts.ttlSeconds * 1000) return null;
      for (const file of [FILES.providers, FILES.static, FILES.models]) {
        const expected = meta.files[file];
        if (typeof expected !== "string") return null;
        const bytes = await readFile(join(dir, file));
        if (createHash("sha256").update(bytes).digest("hex") !== expected) return null;
      }
      return await readDir(dir);
    } catch {
      return null;
    }
  }

  private async writeDiskCache(p: unknown, s: unknown, m: unknown): Promise<void> {
    const dir = this.opts.cacheDir;
    if (!dir || this.opts.ttlSeconds === 0) return;
    await mkdir(dir, { recursive: true });
    // Always write the complete set (empty placeholders when a model file
    // could not be fetched) so a new providers.json is never paired with
    // stale model files from a previous fetch. Each file is written to a
    // temp name and renamed into place; meta.json (with per-file hashes) is
    // renamed last, so any interrupted update fails hash verification on
    // read and is treated as a miss rather than a mixed catalog.
    const contents: Record<string, string> = {
      [FILES.providers]: JSON.stringify(p),
      [FILES.static]: JSON.stringify(s ?? {}),
      [FILES.models]: JSON.stringify(m ?? {}),
    };
    const token = `${process.pid}-${randomUUID()}`;
    const temps: string[] = [];
    try {
      for (const [file, text] of Object.entries(contents)) {
        const tmp = join(dir, `.${file}.${token}.tmp`);
        temps.push(tmp);
        await writeFile(tmp, text);
      }
      const metaTmp = join(dir, `.meta.json.${token}.tmp`);
      temps.push(metaTmp);
      await writeFile(
        metaTmp,
        JSON.stringify({
          data_url: this.opts.dataUrl,
          fetched_at: new Date().toISOString(),
          files: Object.fromEntries(
            Object.entries(contents).map(([file, text]) => [file, createHash("sha256").update(text).digest("hex")]),
          ),
        }),
      );
      for (const file of Object.keys(contents)) {
        await rename(join(dir, `.${file}.${token}.tmp`), join(dir, file));
      }
      await rename(metaTmp, join(dir, "meta.json"));
    } finally {
      await Promise.all(temps.map((tmp) => rm(tmp, { force: true }).catch(() => {})));
    }
  }
}
