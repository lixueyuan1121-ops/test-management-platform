# --- build stage ---
FROM node:20-alpine AS build
WORKDIR /app
COPY package.json ./
RUN npm config set registry https://registry.npmmirror.com && npm install --include=dev
COPY . .
RUN npm run build

# --- serve stage ---
FROM nginx:alpine
COPY --from=build /app/dist /usr/share/nginx/html
# 前端 SPA 反代 /api 到后端。任务上传需为 HTML 的 JSON 转义、需求文档的 Base64 编码和表单字段预留空间。
RUN printf 'server {\n\
  listen 80;\n\
  client_max_body_size 21m;\n\
  location / { root /usr/share/nginx/html; index index.html; try_files $uri $uri/ /index.html; }\n\
  location ~ ^/api/(hooks/)?signcheck$ { client_max_body_size 0; proxy_request_buffering off; proxy_http_version 1.1; proxy_pass http://backend:8000; proxy_set_header Host $http_host; }\n\
  location ~ ^/api/tasks(/[0-9]+)?/?$ { client_max_body_size 104m; proxy_pass http://backend:8000; proxy_set_header Host $http_host; proxy_set_header X-Real-IP $remote_addr; }\n\
  location /api/ { proxy_pass http://backend:8000; proxy_set_header Host $http_host; proxy_set_header X-Real-IP $remote_addr; }\n\
  location /uploads/ { proxy_pass http://backend:8000; proxy_set_header Host $http_host; }\n\
}\n' > /etc/nginx/conf.d/default.conf
EXPOSE 80
