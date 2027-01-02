# syntax=docker/dockerfile:1
FROM node:22-alpine AS build
WORKDIR /src
ENV NEXT_TELEMETRY_DISABLED=1
COPY package.json package-lock.json ./
# As in backend/Dockerfile: on a slow or shaky line it starts again, and what has arrived is kept.
RUN --mount=type=cache,target=/root/.npm \
    for try in 1 2 3 4 5 6 7 8; do \
      npm ci --no-fund --no-audit --no-update-notifier --prefer-offline --maxsockets 4 --fetch-timeout 60000 && exit 0; \
      echo "Try $try of 8 did not finish. What has arrived is kept."; sleep 3; \
    done; exit 1
COPY . .
RUN npm run build

FROM node:22-alpine
WORKDIR /srv
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 PORT=3000 HOSTNAME=0.0.0.0
COPY --from=build /src/.next/standalone ./
COPY --from=build /src/.next/static ./.next/static
COPY --from=build /src/public ./public
USER 1000:1000
EXPOSE 3000
CMD ["node", "server.js"]
