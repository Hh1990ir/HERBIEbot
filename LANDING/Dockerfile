# ─────────────────────────────────────────────────────────────────────────────
# H.E.R.B.I.E Landing + Admin — production image
# Multi-stage: build the Vite front-end, then run the Node/Express server
# (which also exposes the same REST API). SQLite lives on a mounted volume.
#
#   docker build -t herby-landing:latest .
#   docker run -p 4321:4321 --env-file .env -v landing-data:/app/data herby-landing:latest
# ─────────────────────────────────────────────────────────────────────────────

# ---- 1. build the front-end ----
FROM node:24-alpine AS build
WORKDIR /app
COPY package.json package-lock.json* ./
RUN npm install
COPY . .
RUN npm run build

# ---- 2. runtime ----
FROM node:24-alpine AS runtime
WORKDIR /app
ENV NODE_ENV=production \
    LANDING_PORT=4321 \
    DB_PATH=/app/data/landing.db

COPY package.json package-lock.json* ./
RUN npm install --omit=dev

COPY --from=build /app/server ./server
COPY --from=build /app/dist ./dist
COPY --from=build /app/public ./public

# persistent SQLite volume
RUN mkdir -p /app/data
VOLUME ["/app/data"]

EXPOSE 4321
HEALTHCHECK --interval=30s --timeout=4s --start-period=8s --retries=3 \
  CMD wget -qO- http://127.0.0.1:4321/api/public/content >/dev/null 2>&1 || exit 1

CMD ["node", "server/index.js"]
