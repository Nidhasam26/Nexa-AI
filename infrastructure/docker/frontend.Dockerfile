# syntax=docker/dockerfile:1.7
# Production-ready multi-stage Dockerfile for Nexa-AI Frontend (Next.js)
# NOTE: On machines with ~3.77 GB Docker RAM, prefer running Next.js natively
# on the host machine during local development.

FROM node:24-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json* ./
RUN npm ci --no-audit --no-fund

FROM node:24-alpine AS builder
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN npm run build

FROM node:24-alpine AS runtime
ENV NODE_ENV=production
WORKDIR /app

RUN addgroup -S nexa && adduser -S nexa -G nexa

COPY --from=builder /app/package.json ./package.json
COPY --from=builder /app/next.config.ts ./next.config.ts
COPY --from=builder /app/public* ./public/
COPY --from=builder /app/.next ./.next
COPY --from=builder /app/node_modules ./node_modules

USER nexa

EXPOSE 3000

CMD ["npm", "run", "start"]
