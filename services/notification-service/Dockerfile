# notification-service. Сборка из корня репозитория (нужна общая библиотека libs/common):
#   docker build -f services/notification-service/Dockerfile -t food-delivery/notification-service:1.0 .
#
# Multi-stage:
#   builder — ставит зависимости в виртуальное окружение /opt/venv (здесь же временные файлы сборки);
#   runtime — чистый python:3.12-slim, в него копируется только готовое /opt/venv и код сервиса.
# Слои идут от редко меняющихся к часто меняющимся: правка кода сервиса или libs/common
# не переустанавливает FastAPI/SQLAlchemy — эти слои берутся из кэша.
# Секретов в образе нет: пароли, JWT_SECRET и т.п. приходят через переменные окружения (Secret в Kubernetes).

ARG PYTHON_IMAGE=python:3.12-slim

# ---------- 1. builder ----------
FROM ${PYTHON_IMAGE} AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
WORKDIR /build

# 1) Зависимости общей библиотеки. Копируем ТОЛЬКО pyproject.toml и ставим пакет-заглушку:
#    слой пересобирается, только когда меняется список зависимостей, а не код common
COPY libs/common/pyproject.toml common/pyproject.toml
RUN mkdir common/common && touch common/common/__init__.py && pip install ./common

# 2) Собственные зависимости сервиса
COPY services/notification-service/requirements.txt requirements.txt
RUN pip install -r requirements.txt

# 3) Настоящий код libs/common — без повторной установки зависимостей
COPY libs/common/common common/common
RUN pip install --no-deps --force-reinstall ./common

# ---------- 2. runtime ----------
FROM ${PYTHON_IMAGE} AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/opt/venv/bin:$PATH"

# Непривилегированный пользователь. UID указан числом — по нему Kubernetes проверяет runAsNonRoot
RUN groupadd --gid 1000 app && useradd --uid 1000 --gid 1000 --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
# Код принадлежит root: приложение может его читать, но не изменить
COPY services/notification-service/app ./app

USER 1000:1000
EXPOSE 8000
# Используется docker / docker compose. Kubernetes HEALTHCHECK игнорирует — там livenessProbe/readinessProbe
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=2)" || exit 1
# exec-форма: uvicorn — PID 1 и сам получает SIGTERM от docker/kubelet → корректное завершение (lifespan shutdown)
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
