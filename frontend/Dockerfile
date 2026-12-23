# docker build -t omniscrape-frontend frontend

# The result is plain files, so it is built once on the machine's own architecture.
FROM --platform=$BUILDPLATFORM node:24-alpine AS build
WORKDIR /src
COPY package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY . .
RUN npm run build && chmod -R a+rX dist


# nginx that runs as an ordinary user and listens on 8080.
FROM nginxinc/nginx-unprivileged:stable-alpine
COPY --chmod=644 nginx.conf /etc/nginx/nginx.conf
COPY --from=build /src/dist /usr/share/nginx/html
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=4 CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/healthz"]
