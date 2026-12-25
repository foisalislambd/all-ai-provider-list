# Build from the repository root so the catalog snapshot can be bundled:
#   docker build -t all-ai-provider-list-mcp -f mcp/Dockerfile .
#   docker run -i --rm all-ai-provider-list-mcp                          # stdio
#   docker run --rm -p 3333:3333 -e MCP_HTTP_TOKEN=change-me-to-a-secret \
#     all-ai-provider-list-mcp --http --host 0.0.0.0
# (Binding 0.0.0.0 without MCP_HTTP_TOKEN is refused; clients then send
#  "Authorization: Bearer <token>".)
FROM node:20-alpine AS build
WORKDIR /app/mcp
COPY mcp/package.json mcp/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY mcp/ ./
COPY data/providers.json data/static_models.json data/models.json /app/data/
RUN npm run build && npm prune --omit=dev

FROM node:20-alpine
WORKDIR /app
ENV NODE_ENV=production \
    LLM_PROVIDERS_CACHE_DIR=/tmp/ai-providers-cache
COPY --from=build /app/mcp/package.json ./package.json
COPY --from=build /app/mcp/README.md ./README.md
COPY --from=build /app/mcp/LICENSE ./LICENSE
COPY --from=build /app/mcp/node_modules ./node_modules
COPY --from=build /app/mcp/dist ./dist
COPY --from=build /app/mcp/snapshot ./snapshot
USER node
EXPOSE 3333
# Meaningful in --http mode (the default stdio mode serves no HTTP port).
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD node -e "fetch('http://127.0.0.1:'+(process.env.PORT||3333)+'/health').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"
ENTRYPOINT ["node", "dist/index.js"]
