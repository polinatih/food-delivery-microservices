# API Gateway: nginx + статика веб-интерфейса. Сборка из корня репозитория:
#   docker build -f gateway/Dockerfile -t food-delivery/gateway:1.0 .
#
# nginx-unprivileged — официальная сборка nginx, которая работает от пользователя nginx (UID 101)
# и слушает 8080: процессу не нужен root, чтобы открыть порт < 1024.
FROM nginxinc/nginx-unprivileged:1.27-alpine

# Конфигурация задаётся снаружи (docker compose / Kubernetes ConfigMap), здесь только значения по умолчанию
# для docker compose. Entrypoint образа при старте прогоняет /etc/nginx/templates/*.template через envsubst;
# фильтр ограничивает подстановку переменными GATEWAY_*, чтобы не задеть переменные nginx ($uri, $host, ...).
ENV NGINX_ENVSUBST_OUTPUT_DIR=/etc/nginx \
    NGINX_ENVSUBST_FILTER=^GATEWAY_ \
    GATEWAY_DNS_RESOLVER=127.0.0.11 \
    GATEWAY_SERVICE_SUFFIX=""

# Слои от редко меняющихся к часто меняющимся: конфиг → страница Swagger → фронтенд
COPY gateway/nginx.conf.template /etc/nginx/templates/nginx.conf.template
COPY gateway/docs-index.html /usr/share/nginx/html/docs/index.html
COPY frontend /usr/share/nginx/html/app

EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --retries=3 CMD wget -qO- http://127.0.0.1:8080/health || exit 1
# CMD/ENTRYPOINT наследуются из базового образа: /docker-entrypoint.sh nginx -g "daemon off;"
