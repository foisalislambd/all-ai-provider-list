import { describe, expect, it } from "vitest";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
// @ts-expect-error plain JS helper
import { runSmoke, TOOL_CALLS } from "./smoke.mjs";

const BIN = fileURLToPath(new URL("../dist/index.js", import.meta.url));

describe("stdio smoke (SDK client)", () => {
  it("lists every tool and calls each one", async () => {
    const r = await runSmoke();
    expect(r.tools.sort()).toEqual(Object.keys(TOOL_CALLS).sort());
    expect(r.resources).toBeGreaterThan(700);
    expect(r.prompts).toEqual(expect.arrayContaining(["pick-provider", "setup-provider", "compare-providers", "find-model"]));
  });
});

describe("Streamable HTTP mode", () => {
  it("serves /health and MCP over /mcp", async () => {
    const port = 30000 + Math.floor(Math.random() * 20000);
    const child = spawn(process.execPath, [BIN, "--http", "--offline", "--port", String(port)], { stdio: ["ignore", "ignore", "pipe"] });
    try {
      await new Promise<void>((resolve, reject) => {
        const t = setTimeout(() => reject(new Error("server did not start")), 10000);
        child.stderr!.on("data", (d) => {
          if (String(d).includes("listening")) { clearTimeout(t); resolve(); }
        });
      });
      const health = await (await fetch(`http://127.0.0.1:${port}/health`)).json();
      expect(health.ok).toBe(true);
      const { Client } = await import("@modelcontextprotocol/sdk/client/index.js");
      const { StreamableHTTPClientTransport } = await import("@modelcontextprotocol/sdk/client/streamableHttp.js");
      const client = new Client({ name: "http-smoke", version: "1.0.0" });
      await client.connect(new StreamableHTTPClientTransport(new URL(`http://127.0.0.1:${port}/mcp`)));
      const { tools } = await client.listTools();
      expect(tools.length).toBe(13);
      const r = await client.callTool({ name: "get_provider", arguments: { provider: "groq" } });
      expect((r.structuredContent as { slug: string }).slug).toBe("groq");
      await client.close();
    } finally {
      child.kill();
    }
  });
});

describe("HTTP security and CLI validation", () => {
  async function startHttp(args: string[], env: Record<string, string> = {}) {
    const port = 30000 + Math.floor(Math.random() * 20000);
    const child = spawn(process.execPath, [BIN, "--http", "--offline", "--port", String(port), ...args], {
      stdio: ["ignore", "ignore", "pipe"],
      env: { ...process.env, LLM_PROVIDERS_CACHE_DIR: "off", ...env },
    });
    let stderr = "";
    child.stderr!.on("data", (d) => { stderr += String(d); });
    await new Promise<void>((resolve, reject) => {
      const t = setTimeout(() => reject(new Error(`server did not start: ${stderr}`)), 10000);
      const check = () => {
        if (stderr.includes("listening")) { clearTimeout(t); resolve(); }
      };
      child.stderr!.on("data", check);
      child.on("exit", (code) => { clearTimeout(t); reject(new Error(`server exited ${code}: ${stderr}`)); });
    });
    return { child, port };
  }

  it("requires the bearer token and rejects foreign origins", async () => {
    const { child, port } = await startHttp([], { MCP_HTTP_TOKEN: "test-secret-token" });
    try {
      const noToken = await fetch(`http://127.0.0.1:${port}/mcp`, { method: "POST", body: "{}" });
      expect(noToken.status).toBe(401);
      const wrongToken = await fetch(`http://127.0.0.1:${port}/mcp`, {
        method: "POST",
        body: "{}",
        headers: { authorization: "Bearer wrong" },
      });
      expect(wrongToken.status).toBe(401);
      const evilOrigin = await fetch(`http://127.0.0.1:${port}/mcp`, {
        method: "POST",
        body: "{}",
        headers: { authorization: "Bearer test-secret-token", origin: "https://evil.example" },
      });
      expect(evilOrigin.status).toBe(403);
      const health = await fetch(`http://127.0.0.1:${port}/health`);
      expect(health.status).toBe(200);
    } finally {
      child.kill();
    }
  });

  it("refuses a non-loopback bind without MCP_HTTP_TOKEN", async () => {
    const port = 30000 + Math.floor(Math.random() * 20000);
    const child = spawn(process.execPath, [BIN, "--http", "--offline", "--host", "0.0.0.0", "--port", String(port)], {
      stdio: ["ignore", "ignore", "pipe"],
      env: { ...process.env, LLM_PROVIDERS_CACHE_DIR: "off", MCP_HTTP_TOKEN: "" },
    });
    let stderr = "";
    child.stderr!.on("data", (d) => { stderr += String(d); });
    const code = await new Promise<number | null>((resolve) => child.on("exit", resolve));
    expect(code).not.toBe(0);
    expect(stderr).toMatch(/Refusing to bind non-loopback/);
  });

  it("rejects invalid --port/--ttl and unknown or positional args", async () => {
    const run = (args: string[]) =>
      new Promise<{ code: number | null; stderr: string }>((resolve) => {
        const child = spawn(process.execPath, [BIN, ...args], { stdio: ["ignore", "ignore", "pipe"] });
        let stderr = "";
        child.stderr!.on("data", (d) => { stderr += String(d); });
        child.on("exit", (code) => resolve({ code, stderr }));
      });
    for (const args of [["--port", "0"], ["--port", "99999"], ["--port", "abc"], ["--ttl", "-5"], ["--ttl", "soon"], ["--bogus"], ["positional"]]) {
      const { code, stderr } = await run(args);
      expect(code, args.join(" ")).toBe(2);
      expect(stderr, args.join(" ")).toMatch(/--help/);
    }
  });
});
