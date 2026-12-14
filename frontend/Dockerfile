FROM node:22-alpine AS build

WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

COPY . .
RUN npm run build

FROM nginx:1.27-alpine
COPY --from=build /app/dist /usr/share/nginx/html
# Official image envsubst's only /etc/nginx/templates/.
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
ENV PAIRTAB_DASHBOARD_LISTEN=127.0.0.1:9001
# Host network: EXPOSE does not publish.
EXPOSE 9001
