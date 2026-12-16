FROM node:24.14.1-alpine AS build
WORKDIR /srv/pi-agent
COPY pi-agent/package*.json ./
RUN npm ci --no-audit --no-fund
COPY pi-agent/tsconfig.json ./
COPY pi-agent/src ./src
RUN npm run build

FROM node:24.14.1-alpine
ENV NODE_ENV=production
WORKDIR /srv/pi-agent
COPY --from=build /srv/pi-agent/package*.json ./
RUN npm ci --omit=dev --no-audit --no-fund
COPY --from=build /srv/pi-agent/dist ./dist
USER node
EXPOSE 8091
CMD ["node", "dist/server.js"]
