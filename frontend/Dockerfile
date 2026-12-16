# syntax=docker/dockerfile:1
# KoreAI Control Center (Next.js, standalone output). Build context: frontend/
FROM node:20-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

FROM node:20-alpine AS build
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN mkdir -p public && npm run build

FROM node:20-alpine AS runtime
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3000 \
    HOSTNAME=0.0.0.0
RUN addgroup -S -g 10001 koreai && adduser -S -u 10001 -G koreai koreai
COPY --from=build --chown=koreai:koreai /app/.next/standalone ./
COPY --from=build --chown=koreai:koreai /app/.next/static ./.next/static
COPY --from=build --chown=koreai:koreai /app/public ./public
USER koreai
EXPOSE 3000
HEALTHCHECK --interval=15s --timeout=3s --start-period=15s --retries=5 \
  CMD wget -qO- http://127.0.0.1:3000/ >/dev/null || exit 1
CMD ["node", "server.js"]
