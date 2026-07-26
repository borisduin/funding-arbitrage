# ---- Stage 1: build ----
FROM node:22-alpine AS build
WORKDIR /app
COPY package.json package-lock.json* ./
RUN npm install --no-audit --no-fund
COPY tsconfig.json vite.config.ts vitest.config.ts svelte.config.js tailwind.config.js postcss.config.js ./
COPY index.html ./
COPY public ./public
COPY src ./src
COPY tests ./tests
RUN npm run build

# ---- Stage 2: serve via nginx ----
FROM nginx:1.27-alpine
# SPA: send everything to /index.html so client-side routes work.
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
HEALTHCHECK --interval=10s --timeout=3s CMD wget -qO- http://localhost/ >/dev/null 2>&1 || exit 1
