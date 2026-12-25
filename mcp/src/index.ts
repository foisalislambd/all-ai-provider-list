#!/usr/bin/env node
import { createHash, timingSafeEqual, webcrypto } from "node:crypto";
import { createServer as createHttpServer, type IncomingMessage, type ServerResponse } from "node:http";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { StreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/streamableHttp.js";
import { CatalogStore, type LoaderOptions } from "./data.js";
import { createServer } from "./server.js";
import { clientConfig, CLIENTS } from "./clients.js";
import { VERSION } from "./version.js";

// Node 18 has no global `crypto`; the SDK's HTTP transport expects Web Crypto.
if (!(globalThis as { crypto?: unknown }).crypto) {
  Object.defineProperty(globalThis, "crypto", { value: webcrypto, configurable: true });
}

const HELP = `all-ai-provider-list-mcp v${VERSION}
MCP server for 700+ LLM / AI API providers (github.com/foisalislambd/all-ai-provider-list)

Usage:
  npx -y all-ai-provider-list-mcp                 # stdio (default; what MCP clients run)
  npx -y all-ai-provider-list-mcp --http          # Streamable HTTP on http://127.0.0.1:3333/mcp
  npx -y all-ai-provider-list-mcp --print-config cursor

Options:
  --http                 Serve Streamable HTTP instead of stdio
  --port <n>             HTTP port (default 3333, or $PORT)
  --host <addr>          HTTP bind address (default 127.0.0.1; use 0.0.0.0 in Docker)
  --offline              Use only the bundled snapshot (no network)
  --data-dir <path>      Read providers.json etc. from a local folder (e.g. ./data)
  --data-url <url>       Base URL that serves providers.json, static_models.json, models.json
  --ttl <seconds>        In-memory/disk cache TTL (default 3600; 0 disables caching)
  --print-config <client>  Print the MCP config for: ${CLIENTS.join(", ")}
  --version, -v          Print version
  --help, -h             Show this help

Environment:
  HOST, PORT             HTTP bind address/port defaults (same as --host/--port)
  LLM_PROVIDERS_DATA_URL, LLM_PROVIDERS_DATA_DIR, LLM_PROVIDERS_OFFLINE=1,
  LLM_PROVIDERS_CACHE_TTL (seconds; 0 disables caching),
  LLM_PROVIDERS_CACHE_DIR (empty/"off" disables disk cache),
  LLM_PROVIDERS_FETCH_TIMEOUT_MS,
  MCP_HTTP_TOKEN         Require "Authorization: Bearer <token>" in --http mode.
                         Required when binding a non-loopback address (e.g. 0.0.0.0).
  MCP_ALLOWED_HOSTS      Extra comma-separated Host header values allowed in
                         --http mode (for a domain/reverse proxy), e.g. "mcp.example.com"
  MCP_ALLOWED_ORIGINS    Extra comma-separated Origin values allowed in --http
                         mode, e.g. "https://app.example.com"
`;

interface Cli {
  http: boolean;
  port: number;
  host: string;
  loader: LoaderOptions;
  printConfig?: string;
}

function parsePort(raw: string, source: string): number {
  if (!/^\d+$/.test(raw.trim())) throw new Error(`${source} must be an integer port (1-65535), got "${raw}". See --help.`);
  const port = Number(raw);
  if (port < 1 || port > 65535) throw new Error(`${source} must be between 1 and 65535, got ${port}. See --help.`);
  return port;
}

function parseTtl(raw: string): number {
  const ttl = Number(raw);
  if (raw.trim() === "" || !Number.isFinite(ttl) || ttl < 0) {
    throw new Error(`--ttl must be a finite number of seconds >= 0 (0 disables caching), got "${raw}". See --help.`);
  }
  return ttl;
}

function parseArgs(argv: string[]): Cli {
  const cli: Cli = {
    http: false,
    port: process.env.PORT ? parsePort(process.env.PORT, "$PORT") : 3333,
    host: process.env.HOST || "127.0.0.1",
    loader: {},
  };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    const val = () => {
      const v = argv[++i];
      if (v === undefined || v.startsWith("--")) throw new Error(`${a} needs a value. See --help.`);
      return v;
    };
    switch (a) {
      case "--http": cli.http = true; break;
      case "--port": cli.port = parsePort(val(), "--port"); break;
      case "--host": {
        const host = val();
        if (!host.trim() || /\s/.test(host)) throw new Error(`--host must be a bind address without spaces, got "${host}". See --help.`);
        cli.host = host;
        break;
      }
      case "--offline": cli.loader.offline = true; break;
      case "--data-dir": cli.loader.dataDir = val(); break;
      case "--data-url": cli.loader.dataUrl = val(); break;
      case "--ttl": cli.loader.ttlSeconds = parseTtl(val()); break;
      case "--print-config": cli.printConfig = val(); break;
      case "--version": case "-v": process.stdout.write(`${VERSION}\n`); process.exit(0);
      case "--help": case "-h": process.stdout.write(HELP); process.exit(0);
      default:
        throw new Error(
          a.startsWith("-")
            ? `Unknown option ${a}. See --help.`
            : `Unexpected argument "${a}". Usage: all-ai-provider-list-mcp [--http] [--port <n>] [--host <addr>] [--offline] [--print-config <client>]. See --help.`,
        );
    }
  }
  return cli;
}

function isLoopbackHost(host: string): boolean {
  const h = host.trim().toLowerCase().replace(/^\[|\]$/g, "");
  return h === "localhost" || h === "::1" || /^127(?:\.\d{1,3}){3}$/.test(h);
}

function envList(name: string): string[] {
  return (process.env[name] ?? "").split(",").map((v) => v.trim()).filter(Boolean);
}

/**
 * Host/Origin allowlists for DNS-rebinding protection. Loopback names (with
 * and without the port) are always allowed; a specific non-wildcard bind
 * address is allowed; anything else (a public domain, a reverse proxy) must
 * be opted in via MCP_ALLOWED_HOSTS / MCP_ALLOWED_ORIGINS.
 */
function allowedHostsAndOrigins(cli: Cli): { allowedHosts: string[]; allowedOrigins: string[] } {
  const hosts = new Set<string>();
  const origins = new Set<string>();
  const addHost = (host: string) => {
    const bare = host.replace(/^\[|\]$/g, "");
    const bracketed = bare.includes(":") ? `[${bare}]` : bare;
    hosts.add(bracketed);
    hosts.add(`${bracketed}:${cli.port}`);
    origins.add(`http://${bracketed}:${cli.port}`);
    origins.add(`https://${bracketed}:${cli.port}`);
    origins.add(`http://${bracketed}`);
    origins.add(`https://${bracketed}`);
  };
  for (const h of ["127.0.0.1", "localhost", "::1"]) addHost(h);
  if (!["0.0.0.0", "::", "*"].includes(cli.host)) addHost(cli.host);
  for (const h of envList("MCP_ALLOWED_HOSTS")) {
    hosts.add(h);
    if (!/:\d+$/.test(h) && !h.endsWith("]")) hosts.add(`${h}:${cli.port}`);
  }
  for (const o of envList("MCP_ALLOWED_ORIGINS")) origins.add(o);
  return { allowedHosts: [...hosts], allowedOrigins: [...origins] };
}

/** Constant-time bearer token check (hash first so length does not leak). */
function tokenMatches(header: string | undefined, token: string): boolean {
  if (!header) return false;
  const given = createHash("sha256").update(header).digest();
  const expected = createHash("sha256").update(`Bearer ${token}`).digest();
  return timingSafeEqual(given, expected);
}

async function readBody(req: IncomingMessage): Promise<unknown> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const c of req) {
    size += (c as Buffer).length;
    if (size > 4 * 1024 * 1024) throw new Error("body too large");
    chunks.push(c as Buffer);
  }
  if (!chunks.length) return undefined;
  return JSON.parse(Buffer.concat(chunks).toString("utf8"));
}

function sendJson(res: ServerResponse, status: number, body: unknown) {
  res.writeHead(status, { "content-type": "application/json" });
  res.end(JSON.stringify(body));
}

async function runHttp(cli: Cli) {
  const store = new CatalogStore(cli.loader);
  const token = process.env.MCP_HTTP_TOKEN;
  if (!isLoopbackHost(cli.host) && !token) {
    throw new Error(
      `Refusing to bind non-loopback address ${cli.host} without MCP_HTTP_TOKEN set. ` +
        `Set MCP_HTTP_TOKEN to a secret and send it as "Authorization: Bearer <token>", or bind 127.0.0.1.`,
    );
  }
  const { allowedHosts, allowedOrigins } = allowedHostsAndOrigins(cli);
  const http = createHttpServer(async (req, res) => {
    try {
      const url = new URL(req.url ?? "/", "http://localhost");
      if (url.pathname === "/health" || url.pathname === "/healthz") {
        const c = store.peek();
        return sendJson(res, 200, { ok: true, version: VERSION, providers: c?.providers.length ?? null, source: c?.meta.source ?? null });
      }
      if (url.pathname !== "/mcp") return sendJson(res, 404, { error: "Not found. MCP endpoint is /mcp" });
      // DNS-rebinding protection (also enabled on the transport below):
      // reject foreign Host/Origin before doing any work.
      if (!req.headers.host || !allowedHosts.includes(req.headers.host)) {
        return sendJson(res, 403, { error: "forbidden host" });
      }
      if (req.headers.origin && !allowedOrigins.includes(req.headers.origin)) {
        return sendJson(res, 403, { error: "forbidden origin" });
      }
      if (token && !tokenMatches(req.headers.authorization, token)) return sendJson(res, 401, { error: "unauthorized" });
      if (req.method !== "POST") {
        // Stateless server: no SSE stream / session to resume.
        res.writeHead(405, { allow: "POST" }).end(JSON.stringify({ jsonrpc: "2.0", error: { code: -32000, message: "Method not allowed." }, id: null }));
        return;
      }
      const body = await readBody(req);
      const { server } = createServer({ store });
      const transport = new StreamableHTTPServerTransport({
        sessionIdGenerator: undefined,
        enableJsonResponse: true,
        enableDnsRebindingProtection: true,
        allowedHosts,
        allowedOrigins,
      });
      res.on("close", () => {
        void transport.close();
        void server.close();
      });
      await server.connect(transport);
      await transport.handleRequest(req, res, body);
    } catch (err) {
      if (!res.headersSent) sendJson(res, 400, { jsonrpc: "2.0", error: { code: -32700, message: (err as Error).message }, id: null });
    }
  });
  http.listen(cli.port, cli.host, () => {
    process.stderr.write(`all-ai-provider-list-mcp v${VERSION} listening on http://${cli.host}:${cli.port}/mcp\n`);
  });
  // Warm the cache in the background.
  store.get().catch((e) => process.stderr.write(`catalog load failed: ${(e as Error).message}\n`));
  const stop = () => http.close(() => process.exit(0));
  process.on("SIGINT", stop);
  process.on("SIGTERM", stop);
}

async function runStdio(cli: Cli) {
  const { server, store } = createServer(cli.loader);
  const transport = new StdioServerTransport();
  await server.connect(transport);
  // Warm the cache without blocking the handshake. Errors surface on first tool call.
  store.get().catch(() => {});
  process.stderr.write(`all-ai-provider-list-mcp v${VERSION} running on stdio\n`);
}

async function main() {
  let cli: Cli;
  try {
    cli = parseArgs(process.argv.slice(2));
  } catch (e) {
    process.stderr.write(`${(e as Error).message}\n`);
    process.exit(2);
  }
  if (cli.printConfig) {
    const out = clientConfig(cli.printConfig);
    if (!out) {
      process.stderr.write(`Unknown client "${cli.printConfig}". Choose one of: ${CLIENTS.join(", ")}\n`);
      process.exit(2);
    }
    process.stdout.write(out.endsWith("\n") ? out : `${out}\n`);
    return;
  }
  if (cli.http) await runHttp(cli);
  else await runStdio(cli);
}

main().catch((err) => {
  process.stderr.write(`fatal: ${(err as Error).stack ?? err}\n`);
  process.exit(1);
});
