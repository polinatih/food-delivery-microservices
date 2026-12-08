# Одноразовый контейнер с демо-данными (docker compose: сервис demo-seed, Kubernetes: Job demo-seed).
#   docker build -f scripts/seed.Dockerfile -t food-delivery/demo-seed:1.0 .
# Скрипт использует только стандартную библиотеку Python — зависимости ставить не нужно.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY scripts/seed_demo.py /opt/seed/seed_demo.py

# nobody: скрипту не нужны ни права root, ни домашний каталог
USER 65534:65534
ENTRYPOINT ["python", "/opt/seed/seed_demo.py"]
# Адрес gateway можно переопределить аргументом: --base http://...
CMD ["--base", "http://gateway"]
