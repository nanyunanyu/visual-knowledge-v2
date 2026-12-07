FROM node:22-alpine AS build
WORKDIR /frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend ./
RUN npm run build

FROM nginx:1.28-alpine
RUN apk add --no-cache apache2-utils
COPY deploy/nginx.conf.template /etc/nginx/templates/default.conf.template
COPY deploy/frontend-entrypoint.sh /docker-entrypoint.d/90-basic-auth.sh
RUN chmod +x /docker-entrypoint.d/90-basic-auth.sh
COPY --from=build /frontend/dist /usr/share/nginx/html
