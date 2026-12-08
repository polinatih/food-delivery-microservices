# Лабораторная работа №3. Docker и Kubernetes

Система доставки еды из лабораторной №2 (7 микросервисов на FastAPI, PostgreSQL, RabbitMQ, API Gateway на nginx)
контейнеризирована и развёрнута в Kubernetes (Minikube). Вся система поднимается одной командой
`kubectl apply -k k8s`, конфигурация и секреты вынесены из образов, у каждого сервиса есть health checks
и лимиты ресурсов, любой backend-сервис масштабируется горизонтально.

Содержание: [Архитектура](#1-архитектура-в-кластере) · [Технологии](#2-технологии-и-альтернативы) ·
[Docker](#3-docker) · [Установка](#4-установка) · [Запуск](#5-запуск) · [Configuration](#6-configuration-configmap-и-secret) ·
[Health checks](#7-health-checks) · [Ресурсы](#8-resource-limits) · [Масштабирование](#9-масштабирование) ·
[Демонстрация](#10-демонстрация-на-защите) · [Тестирование](#11-тестирование) · [Выводы](#12-выводы) ·
[Вопросы к защите](#13-вопросы-к-защите)

---

## 1. Архитектура в кластере

```
                         браузер / curl / e2e-тесты
                                   │
              minikube service  или  kubectl port-forward
                                   │
  namespace food-delivery          ▼
 ┌──────────────────────────────────────────────────────────────────────────────┐
 │                   Service gateway (NodePort 30080 → 8080)                    │
 │                      Deployment gateway — 2 пода nginx                       │
 │                                   │  http://<сервис>.food-delivery.svc.cluster.local:8000
 │      ┌──────────┬──────────┬──────┴─────┬──────────┬──────────┬──────────┐   │
 │      ▼          ▼          ▼            ▼          ▼          ▼          ▼   │
 │    auth    restaurant    order       payment   delivery  notification review │
 │   ×2 пода   ×2 пода     ×2 пода      ×1 под    ×1 под     ×1 под    ×1 под   │
 │   (каждый — Deployment + Service ClusterIP :8000)                            │
 │      │          │          │            │          │          │          │   │
 │      └──────────┴──────────┼────────────┴──────────┴──────────┴──────────┘   │
 │                 ┌──────────┴──────────┐                                      │
 │                 ▼                     ▼                                      │
 │      StatefulSet postgres      StatefulSet rabbitmq                          │
 │      (7 баз, PVC 1Gi)          (food.events, PVC 1Gi)                        │
 │                                                                              │
 │  ConfigMap food-config, gateway-config, postgres-init · Secret food-secrets  │
 │  Job demo-seed (демо-данные через gateway)                                   │
 └──────────────────────────────────────────────────────────────────────────────┘
```

Как это соотносится с docker compose:

| docker compose | Kubernetes |
|---|---|
| `services:` → контейнер | Deployment → ReplicaSet → Pod(ы) |
| имя сервиса в docker-сети (`order-service`) | Service `order-service` (ClusterIP + DNS-имя) |
| `environment:` из `.env` | ConfigMap `food-config` + Secret `food-secrets` |
| `healthcheck:` + `depends_on: service_healthy` | `readinessProbe` / `livenessProbe` / `startupProbe` |
| `volumes: pgdata` | PersistentVolumeClaim из `volumeClaimTemplates` StatefulSet'а |
| `restart: unless-stopped` | контроллер Deployment сам поддерживает нужное число подов |
| `ports: 8080:80` у gateway | Service `gateway` типа NodePort |
| одноразовый `demo-seed` | Job `demo-seed` |

Сервисы обращаются друг к другу только по именам Kubernetes Service (`http://restaurant-service:8000`,
`postgres`, `rabbitmq`), никогда через `localhost`. Наружу открыт только gateway; `/internal/*` endpoint'ы
gateway не проксирует, они доступны только внутри кластера.

## 2. Технологии и альтернативы

| Решение | Почему | Альтернативы |
|---|---|---|
| **Minikube** | разрешён заданием, работает на Windows поверх Docker Desktop, есть `minikube service`, `addons` (metrics-server, ingress), встроенный StorageClass для PVC | kind (кластер в Docker-контейнерах, удобен для CI), k3s/k3d (лёгкий дистрибутив), Docker Desktop Kubernetes |
| **kustomize** (`kubectl apply -k`) | встроен в kubectl, ничего ставить не нужно; правильный порядок применения (Namespace первым), общий namespace и метки; Secret собирается из файла вне Git | Helm (шаблоны и пакеты — избыточно для одного окружения), простой `kubectl apply -f -R` (нужно следить за порядком, Secret пришлось бы хранить в YAML) |
| **StatefulSet** для PostgreSQL и RabbitMQ | у них есть состояние: стабильное имя пода (`postgres-0`, `rabbitmq-0`) и свой том, который переживает пересоздание пода; RabbitMQ хранит данные под именем узла `rabbit@rabbitmq-0` | Deployment + PVC (работает при 1 реплике, но имя пода меняется), managed БД или операторы (CloudNativePG, RabbitMQ Cluster Operator) в production |
| **Один PostgreSQL, 7 баз** | database per service на уровне баз и пользователей (как в лабе 2), экономит память Minikube | отдельный инстанс на сервис — строже изоляция, но ×7 по памяти |
| **nginx-unprivileged** для gateway | официальная сборка nginx, работающая не от root (UID 101, порт 8080) | обычный `nginx` (master-процесс от root), Ingress-контроллер (`minikube addons enable ingress`) |
| **NodePort** для входа | работает в любом Minikube без аддонов | Ingress (маршрутизация по хостам/путям, TLS), LoadBalancer + `minikube tunnel` |

## 3. Docker

Каждый backend-сервис — свой образ со своим Dockerfile (`services/<сервис>/Dockerfile`), плюс образ gateway
(`gateway/Dockerfile`) и образ демо-данных (`scripts/seed.Dockerfile`). Образы собираются из корня репозитория,
потому что все сервисы используют общую библиотеку `libs/common`.

| Образ | Dockerfile | База |
|---|---|---|
| `food-delivery/<сервис>:1.0` ×7 | `services/<сервис>/Dockerfile` | `python:3.12-slim`, multi-stage |
| `food-delivery/gateway:1.0` | `gateway/Dockerfile` | `nginxinc/nginx-unprivileged:1.27-alpine` |
| `food-delivery/demo-seed:1.0` | `scripts/seed.Dockerfile` | `python:3.12-slim` |

Что сделано по требованиям к Dockerfile:

* **Небольшой размер.** `slim`-образ вместо полного `python:3.12`; multi-stage: в итоговый образ копируется
  только готовое виртуальное окружение `/opt/venv` и код сервиса, без исходников сборки и кэша pip
  (`PIP_NO_CACHE_DIR=1`). Alpine не выбран сознательно: под musl часть Python-пакетов приходится
  собирать из исходников, сборка медленнее, а выигрыш — несколько десятков МБ.
  Размеры можно посмотреть командой `docker images --filter "reference=food-delivery/*"`.
* **`.dockerignore`.** В build context не попадают `.env`, `.git`, тесты, документация, `k8s/`, кэши Python.
  Это ускоряет сборку и гарантирует, что секреты из `.env` не окажутся в образе.
* **Кэширование слоёв.** Слои идут от редко меняющихся к часто меняющимся: зависимости `libs/common`
  (сначала копируется только `pyproject.toml` и ставится пакет-заглушка) → зависимости сервиса
  (`requirements.txt`) → код `libs/common` → код сервиса. Правка кода не переустанавливает FastAPI
  и SQLAlchemy, пересборка занимает секунды.
* **Нет секретов в образе.** Пароли, `JWT_SECRET`, `INTERNAL_API_KEY` приходят только через переменные
  окружения: в compose — из `.env`, в Kubernetes — из Secret. Значения по умолчанию в `config.py`
  нужны только для локальных тестов.
* **Не root.** Сервисы работают от пользователя `app` (UID 1000), gateway — от `nginx` (UID 101),
  seed — от `nobody` (65534). UID указан числом: по нему Kubernetes проверяет `runAsNonRoot: true`.
  Код принадлежит root, приложение может его только читать.
* **Корректный CMD.** Exec-форма `CMD ["uvicorn", ...]`: uvicorn — PID 1 и сам получает SIGTERM,
  поэтому при остановке пода корректно отрабатывает `lifespan` (останавливает outbox, закрывает соединения).

Gateway: конфигурация nginx лежит в образе как шаблон `gateway/nginx.conf.template`. При старте entrypoint
образа подставляет в него переменные `GATEWAY_*` (envsubst; фильтр `NGINX_ENVSUBST_FILTER=^GATEWAY_` не
трогает переменные nginx вроде `$uri`). Поэтому один и тот же образ работает в обоих окружениях:

| Переменная | docker compose | Kubernetes |
|---|---|---|
| `GATEWAY_DNS_RESOLVER` | `127.0.0.11` (DNS docker-сети) | `kube-dns.kube-system.svc.cluster.local` (CoreDNS) |
| `GATEWAY_SERVICE_SUFFIX` | пусто | `.food-delivery.svc.cluster.local` |

Суффикс нужен, потому что `resolver` в nginx не использует search-домены из `/etc/resolv.conf`,
и короткое имя `auth-service` он бы не нашёл.

## 4. Установка

Нужны Docker Desktop, Minikube и kubectl (Windows):

```powershell
winget install Kubernetes.minikube
winget install Kubernetes.kubectl      # или пользоваться встроенным: minikube kubectl -- get pods
```

## 5. Запуск

### 5.1. Проверка через Docker Compose

Перед Kubernetes система проверяется в compose — те же образы, одна команда:

```powershell
copy .env.example .env
docker compose up -d --build
docker compose ps                          # все сервисы healthy, demo-seed — exited (0)
```

Веб-интерфейс: http://localhost:8080. Остановить: `docker compose down` (с данными: `down -v`).

### 5.2. Minikube

```powershell
# 1. Кластер. 4 CPU и 6 ГБ — с запасом на 14 подов (PostgreSQL, RabbitMQ, 7 сервисов, gateway)
minikube start --cpus=4 --memory=6g

# 2. Образы: собрать в Docker Desktop и загрузить в Minikube.
#    Minikube использует containerd, а не Docker, поэтому образы копируются в него командой image load
docker compose build
$images = "auth-service","restaurant-service","order-service","payment-service","delivery-service","notification-service","review-service","gateway","demo-seed"
foreach ($i in $images) { minikube image load "food-delivery/${i}:1.0" }
minikube image ls | Select-String food-delivery      # 9 образов: 7 сервисов, gateway, demo-seed

# 3. Секреты: из шаблона, значения поменять
copy k8s\secrets.env.example k8s\secrets.env

# 4. Развёртывание всей системы
kubectl apply -k k8s

# 5. Чтобы не писать -n food-delivery в каждой команде
kubectl config set-context --current --namespace=food-delivery

# 6. Ждём готовности (первый запуск ~1–2 минуты: PostgreSQL инициализирует базы)
kubectl get pods -w
```

Альтернатива шагу 2 — собирать образ сразу внутри Minikube:
`minikube image build -t food-delivery/order-service:1.0 -f services/order-service/Dockerfile .`
(`minikube docker-env` с containerd на Windows не работает).

Доступ к системе:

```powershell
kubectl port-forward svc/gateway 8080:80       # держать окно открытым → http://localhost:8080
# или
minikube service gateway -n food-delivery --url
```

Веб-интерфейс, Swagger (`/docs`), демо-аккаунты — те же, что в лабе 2 (`client@demo.md` / `demo12345` и др.).
Демо-данные загружает Job: `kubectl logs job/demo-seed`.
RabbitMQ UI: `kubectl port-forward svc/rabbitmq 15672:15672` → http://localhost:15672.

После изменения кода: `docker compose build`, `minikube image load food-delivery/<сервис>:1.0`, затем
`kubectl rollout restart deployment/<сервис>` — тег `1.0` тот же, поэтому Kubernetes сам не узнает о новом образе.

Удалить всё: `kubectl delete namespace food-delivery` (тома PostgreSQL и RabbitMQ удалятся вместе с namespace).
Остановить Minikube: `minikube stop`.

## 6. Configuration: ConfigMap и Secret

Конфигурация полностью вне образа — образ один, окружения разные.

**ConfigMap `food-config`** (`k8s/configmap.yaml`) — несекретные параметры, подключаются ко всем сервисам
через `envFrom`:

| Ключ | Значение | Зачем |
|---|---|---|
| `LOG_LEVEL` | `INFO` | уровень логирования |
| `DATABASE_HOST`, `DATABASE_PORT` | `postgres`, `5432` | адрес БД — имя Service |
| `RABBITMQ_HOST`, `RABBITMQ_PORT` | `rabbitmq`, `5672` | адрес брокера |
| `AUTH_SERVICE_URL`, `RESTAURANT_SERVICE_URL`, `ORDER_SERVICE_URL` | `http://<сервис>:8000` | синхронные REST-вызовы |
| `HTTP_TIMEOUT`, `HTTP_RETRIES`, `OUTBOX_POLL_SECONDS` | `5`, `2`, `2` | устойчивость |
| `ACCESS_TOKEN_TTL_MINUTES`, `PAYMENT_TIMEOUT_MINUTES`, `MAX_ATTEMPTS`, `MAX_ACTIVE_PER_COURIER`, `ADMIN_EMAIL` | | бизнес-настройки отдельных сервисов |

**ConfigMap `gateway-config`** — `GATEWAY_DNS_RESOLVER` и `GATEWAY_SERVICE_SUFFIX` (см. раздел 3).
**ConfigMap `postgres-init`** — скрипт создания 7 баз и пользователей.

**Secret `food-secrets`** собирается kustomize из `k8s/secrets.env`. Этого файла нет в Git (`.gitignore`),
в репозитории только шаблон `k8s/secrets.env.example`. Внутри: `POSTGRES_PASSWORD`, `*_DB_PASSWORD` (7 шт.),
`RABBITMQ_USER`, `RABBITMQ_PASSWORD`, `JWT_SECRET`, `INTERNAL_API_KEY`, `ADMIN_PASSWORD`.

Решения:

* **Каждый сервис получает только свои секреты.** Секреты подключены по одному ключу (`secretKeyRef`), а не
  целиком: order-service знает пароль только от `order_db`.
* **Строка подключения собирается в манифесте** из ConfigMap и Secret, код сервисов не менялся:
  ```yaml
  - name: DATABASE_URL
    value: postgresql+asyncpg://orders:$(DB_PASSWORD)@$(DATABASE_HOST):$(DATABASE_PORT)/order_db
  ```
  `$(VAR)` раскрывает сам Kubernetes из `envFrom` и переменных, объявленных выше в списке `env`.
* **Хеш в имени Secret.** kustomize называет Secret `food-secrets-<хеш содержимого>` и подставляет это имя
  во все ссылки. Изменился пароль — изменилось имя — Deployment'ы перезапускаются сами.
  ConfigMap'ы применены как обычные манифесты: после их изменения нужен `kubectl rollout restart deployment`.
* **Secret ≠ шифрование.** Значения в Secret только закодированы в base64. Защищают их RBAC и шифрование
  etcd; в production — External Secrets / Vault / Sealed Secrets, чтобы и в Git хранить только зашифрованное.
* `enableServiceLinks: false`: Kubernetes по умолчанию добавляет в каждый под переменные вроде
  `POSTGRES_PORT=tcp://10.96.x.x:5432` для всех Service namespace'а. Они не нужны (есть DNS) и могут
  конфликтовать с настройками образов, поэтому отключены.

> **Важно про пароли БД.** Скрипт `postgres-init` выполняется только при первой инициализации пустого тома.
> Если поменять `*_DB_PASSWORD` в `secrets.env` после первого запуска, сервисы получат новый пароль, а в базе
> останется старый. Для учебного стенда проще удалить данные: `kubectl delete namespace food-delivery`
> и развернуть заново.

## 7. Health checks

Endpoint'ы были сделаны ещё в лабе 2 (`libs/common/common/health.py`):

* `GET /health` — **liveness**: процесс жив и отвечает. Зависимости не проверяет, иначе падение
  PostgreSQL приводило бы к бесконечным перезапускам всех сервисов.
* `GET /ready` — **readiness**: доступны ли PostgreSQL (`SELECT 1`) и RabbitMQ. Если нет — 503.

В Kubernetes у каждого backend-сервиса три пробы:

| Проба | Endpoint | Параметры | Что делает Kubernetes при отказе |
|---|---|---|---|
| `startupProbe` | `/health` | каждые 2 с, до 45 раз (90 с) | пока не прошла, остальные пробы не работают; не прошла за 90 с — перезапуск контейнера |
| `livenessProbe` | `/health` | каждые 10 с, 3 отказа подряд | **перезапускает** контейнер |
| `readinessProbe` | `/ready` | каждые 5 с, 3 отказа подряд | **убирает под из балансировки** Service (не перезапускает) |

`startupProbe` нужен, потому что при старте сервис ждёт БД и создаёт таблицы — до 60 с. Без неё пришлось бы
ставить большой `initialDelaySeconds` у liveness, и зависший сервис обнаруживался бы с той же задержкой.

PostgreSQL проверяется командой `pg_isready`, RabbitMQ — `rabbitmq-diagnostics`. Gateway отвечает на
`/health` сам, не обращаясь к сервисам: падение одного сервиса не должно отключать вход во всю систему.

В Kubernetes нет `depends_on`: все поды стартуют одновременно. Порядок обеспечивают сами сервисы
(повторные попытки подключения к БД и брокеру) и readiness: пока зависимостей нет, под не получает трафик.

Директива `HEALTHCHECK` в Dockerfile используется docker и compose; Kubernetes её игнорирует.

## 8. Resource limits

| Компонент | requests (CPU / память) | limits (CPU / память) | Почему |
|---|---|---|---|
| backend-сервисы | 50m / 128Mi | 500m / 256Mi | Python-процесс с FastAPI, SQLAlchemy и aio-pika в покое занимает ~80–100 MiB; запас на пиковую нагрузку |
| auth-service | 50m / 128Mi | **1000m** / 256Mi | хеширование паролей PBKDF2 (200 000 итераций) нагружает CPU при каждом входе |
| gateway | 25m / 32Mi | 250m / 128Mi | nginx очень лёгкий |
| PostgreSQL, RabbitMQ | 100m / 256Mi | 1000m / 512Mi | |
| demo-seed | 10m / 32Mi | 200m / 64Mi | короткий скрипт на стандартной библиотеке |

`requests` — гарантированный минимум, по нему планировщик выбирает узел (сумма requests всех подов должна
поместиться в Minikube). `limits` — потолок: при превышении CPU контейнер притормаживается (throttling),
при превышении памяти — убивается (OOMKilled) и перезапускается. Реальное потребление:
`minikube addons enable metrics-server`, затем `kubectl top pods`.

Также в манифестах: `readOnlyRootFilesystem: true` (запись только в `emptyDir` `/tmp`),
`allowPrivilegeEscalation: false`, `capabilities: drop: [ALL]`, `seccompProfile: RuntimeDefault`,
`automountServiceAccountToken: false` (сервисам не нужен доступ к Kubernetes API).

## 9. Масштабирование

Любой backend-сервис можно запустить в нескольких репликах:

```powershell
kubectl scale deployment order-service --replicas=3
kubectl get pods -l app=order-service
```

Service `order-service` сам распределяет запросы между всеми готовыми подами. В каждом ответе сервиса есть
заголовок `X-Served-By` с именем пода, так что балансировку видно прямо в ответах.

Что пришлось учесть, чтобы реплики не мешали друг другу:

* **Transactional outbox.** Фоновая задача каждой реплики читает неотправленные события из таблицы `outbox`.
  При двух репликах обе брали бы одни и те же строки и публиковали событие дважды. Теперь выборка идёт
  через `SELECT ... FOR UPDATE SKIP LOCKED` (`services/*/app/outbox.py`): строку, захваченную одной
  репликой, другая пропускает. Проверено экспериментом — см. [раздел 11](#эксперимент-outbox-при-нескольких-репликах).
* **Просроченные платежи** (`payment-service/app/logic.py`) — то же самое, иначе `payment.failed`
  ушёл бы дважды.
* **RabbitMQ.** У сервиса одна durable-очередь (`order-service.events`), все реплики — её потребители
  (competing consumers): каждое сообщение получит ровно одна реплика.
* **Старт нескольких реплик.** Создание таблиц повторяется при ошибке, создание администратора и сверка
  доставок идемпотентны (уникальные ключи), поэтому одновременный старт безопасен.
* **Состояние** хранится в PostgreSQL, JWT проверяется без обращения к auth-service: сервисы stateless.

Ограничение: события одного заказа могут обработать разные реплики не в исходном порядке. Защита — конечный
автомат статусов и повтор сообщения (`nack` → повторная доставка → DLQ).

Не масштабируются в этой схеме: PostgreSQL и RabbitMQ (один экземпляр; кластер — задача для операторов).
Ограничение частоты запросов в nginx (`limit_req`) считается в каждом поде gateway отдельно.

Автомасштабирование — в `k8s/optional/hpa-order-service.yaml` (HorizontalPodAutoscaler: 2–5 подов,
цель — 70 % CPU; нужен `minikube addons enable metrics-server`).

## 10. Демонстрация на защите

Подготовка: Minikube запущен, система развёрнута, namespace по умолчанию — `food-delivery`
(`kubectl config set-context --current --namespace=food-delivery`), в отдельном окне
`kubectl port-forward svc/gateway 8080:80`.

**1–3. Pod'ы, Services, Deployments**

```powershell
kubectl get pods -o wide
kubectl get services
kubectl get deployments
kubectl get statefulsets,jobs,configmaps,secrets,pvc
```

**4. Логи**

```powershell
kubectl logs deployment/order-service --tail=20
kubectl logs -l app=restaurant-service --prefix --tail=5    # логи всех реплик, с именем пода
kubectl logs job/demo-seed
```

**5. Работа API** — реальные запросы через gateway:

```powershell
curl.exe -s http://localhost:8080/health
curl.exe -s http://localhost:8080/api/restaurants

$body = @{ email = "client@demo.md"; password = "demo12345" } | ConvertTo-Json
$login = Invoke-RestMethod -Method Post http://localhost:8080/api/auth/login -ContentType "application/json" -Body $body
Invoke-RestMethod http://localhost:8080/api/auth/me -Headers @{ Authorization = "Bearer $($login.access_token)" }

# Полная saga заказа (оформление → оплата → кухня → курьер → доставка) — 7 e2e-сценариев через кластер
$env:E2E_BASE_URL = "http://localhost:8080"; pytest tests/e2e -v
```

Плюс веб-интерфейс http://localhost:8080: войти клиентом, оформить и оплатить заказ (карта `4242 4242 4242 4242`).

**6. Масштабирование**

```powershell
kubectl scale deployment restaurant-service --replicas=3
kubectl get pods -l app=restaurant-service -w           # появились новые поды, стали READY 1/1
1..6 | ForEach-Object { (Invoke-WebRequest http://localhost:8080/api/restaurants -UseBasicParsing).Headers["X-Served-By"] }
kubectl scale deployment restaurant-service --replicas=2
```

В выводе `X-Served-By` чередуются имена разных подов — Service балансирует запросы.

**7. Восстановление**

```powershell
kubectl get pods -l app=order-service
kubectl delete pod <имя-пода-order-service>
kubectl get pods -l app=order-service -w                # Deployment сразу создаёт замену
```

**Дополнительно — readiness в действии** (показывает разницу liveness и readiness):

```powershell
kubectl scale statefulset rabbitmq --replicas=0
kubectl get pods -w        # сервисы переходят в READY 0/1, но НЕ перезапускаются (RESTARTS не растёт)
curl.exe -s http://localhost:8080/api/restaurants       # 503 от gateway: готовых подов нет
kubectl scale statefulset rabbitmq --replicas=1         # через ~0.5–1 мин всё снова READY 1/1 (rabbitmq-0 с тем же томом)
```

**Дополнительно — обновление без простоя:**
`kubectl rollout restart deployment/restaurant-service` и `kubectl rollout status deployment/restaurant-service`:
новые поды поднимаются раньше, чем гасятся старые (`maxUnavailable: 0`), `preStop: sleep 5` даёт
балансировке убрать под до SIGTERM.

## 11. Тестирование

| Что | Как |
|---|---|
| Unit/API-тесты (61), без Docker | `python scripts/run_unit_tests.py` |
| Сборка всех образов | `docker compose build` |
| Система в compose | `docker compose up -d --build`, затем `pytest tests/e2e` |
| Манифесты без применения | `kubectl kustomize k8s` (итоговый YAML), `kubectl apply -k k8s --dry-run=client` |
| Система в Kubernetes | `kubectl port-forward svc/gateway 8080:80` и `$env:E2E_BASE_URL="http://localhost:8080"; pytest tests/e2e` |

Добавлен тест на заголовки ответа (`X-Request-ID`, `X-Served-By`) в `libs/common/tests/test_common.py`.

### Эксперимент: outbox при нескольких репликах

Вопрос: что будет с transactional outbox из лабы 2, если запустить order-service в нескольких репликах?
Скрипт `scripts/experiment_outbox_replicas.py` запускает N экземпляров `OutboxRelay` одновременно на
настоящем PostgreSQL 16 и считает, сколько раз опубликовано каждое событие (вместо RabbitMQ — счётчик,
публикация занимает 10 мс). Работает в отдельной схеме и данные заказов не трогает.

| Режим | Реплик | Событий в outbox | Публикаций | Продублировано событий |
|---|---|---|---|---|
| без блокировки (код лабы 2) | 3 | 300 | **900** | **300 (все)** |
| `FOR UPDATE SKIP LOCKED` | 3 | 300 | 300 | 0 |
| `FOR UPDATE SKIP LOCKED` | 5 | 1000 | 1000 | 0 |

Без блокировки каждая реплика читает одни и те же неотправленные строки, и каждое событие уходит
в брокер столько раз, сколько реплик. Потребители частично защищены идемпотентностью (уникальные ключи),
но notification-service, например, разослал бы уведомления повторно. С `SKIP LOCKED` первая реплика
захватывает пачку строк, остальные их пропускают: дубликатов нет.

Повторить на кластере:

```powershell
kubectl port-forward svc/postgres 5432:5432
python scripts/experiment_outbox_replicas.py --url "postgresql+asyncpg://orders:<ORDER_DB_PASSWORD>@localhost:5432/order_db"
python scripts/experiment_outbox_replicas.py --url "..." --without-lock
```

## 12. Выводы

* Одни и те же образы работают в docker compose и в Kubernetes: всё, что отличается между окружениями
  (адреса, DNS, пароли), передаётся через переменные окружения — ConfigMap и Secret.
* Подготовка к Kubernetes, сделанная в лабе 2 (раздельные `/health` и `/ready`, повторные подключения
  к БД и брокеру, конфигурация через переменные окружения, JSON-логи в stdout), позволила развернуть
  систему без изменения бизнес-кода.
* Горизонтальное масштабирование потребовало одной правки (эксперимент: без неё 3 реплики публиковали каждое событие 3 раза): фоновые задачи, читающие общую таблицу,
  должны захватывать строки (`FOR UPDATE SKIP LOCKED`). Для HTTP-запросов и потребителей RabbitMQ
  несколько реплик работают сразу.
* Kubernetes сам восстанавливает удалённые и упавшие поды, отключает неготовые поды от трафика и обновляет
  сервисы без простоя. В docker compose это пришлось бы делать вручную.

## 13. Вопросы к защите

**Чем Docker отличается от виртуальной машины?**
ВМ эмулирует целый компьютер: гипервизор, своё ядро и полноценная ОС в каждой машине, гигабайты и минуты на
запуск. Контейнер — обычный процесс хоста, изолированный механизмами ядра Linux: namespaces (свои PID, сеть,
файловая система) и cgroups (лимиты CPU и памяти). Ядро общее, поэтому контейнер стартует за доли секунды
и весит десятки–сотни МБ. Плата — более слабая изоляция: уязвимость ядра затрагивает все контейнеры.
На Windows Docker Desktop запускает контейнеры внутри лёгкой Linux-ВМ (WSL 2).

**Зачем нужен Kubernetes?**
Docker запускает контейнеры на одной машине. Kubernetes — оркестратор: мы описываем желаемое состояние
(«3 пода order-service с такими-то настройками»), а контроллеры постоянно приводят к нему реальное —
перезапускают упавшие контейнеры, пересоздают удалённые поды, распределяют поды по узлам, дают сервисам
DNS-имена и балансировку, обновляют без простоя, масштабируют, хранят конфигурацию и секреты.

**Что делает Deployment?**
Описывает, какие поды нужны (шаблон: образ, переменные, пробы, ресурсы) и сколько (`replicas`). Сам
Deployment управляет ReplicaSet'ами, а ReplicaSet — подами. При изменении шаблона Deployment создаёт новый
ReplicaSet и постепенно переносит поды (rolling update), старый остаётся для `kubectl rollout undo`.

**Что делает Service?**
Даёт группе подов (по селектору меток `app: order-service`) постоянное DNS-имя и виртуальный IP. Поды
пересоздаются и меняют IP, а имя `order-service` остаётся. kube-proxy распределяет соединения между
**готовыми** подами (прошедшими readiness). Типы: ClusterIP — только внутри кластера (все сервисы),
NodePort — порт на узле (gateway), LoadBalancer — внешний балансировщик облака.

**Зачем нужны ConfigMap и Secret?**
Чтобы конфигурация не была зашита в образ: один образ — разные окружения. ConfigMap — обычные настройки,
Secret — пароли и ключи: отдельный тип объекта со своими правами доступа (RBAC), в под попадает только
по явной ссылке, может шифроваться в etcd. В Git у нас только шаблон секретов.

**Что происходит при удалении Pod?**
Под получает SIGTERM (до этого выполняется `preStop`), убирается из endpoints Service, через
`terminationGracePeriodSeconds` при необходимости убивается SIGKILL. ReplicaSet видит, что подов меньше,
чем `replicas`, и создаёт новый — с новым именем и IP. Трафик на него пойдёт, когда пройдёт readiness.
У StatefulSet новый под получит то же имя (`postgres-0`) и тот же том — данные сохраняются.

**Как Kubernetes понимает, что сервис работает?**
По пробам, которые kubelet выполняет на узле: `startupProbe` (сервис запустился?), `livenessProbe`
(`/health` — жив ли процесс; нет → перезапуск), `readinessProbe` (`/ready` — доступны ли БД и брокер;
нет → под убирается из балансировки, но не перезапускается). Плюс сам факт, что процесс не завершился.

**Что произойдёт при падении одного сервиса?**
Его под перезапустится (liveness или завершение процесса), остальные реплики продолжат обслуживать
запросы. Если упали все реплики — gateway вернёт 503 только на маршрутах этого сервиса, остальная система
работает. События для него копятся в его durable-очереди RabbitMQ и будут обработаны после восстановления
(подробнее — docs/architecture.md, лаба 2).

**Как приложение масштабируется?**
Горизонтально: `kubectl scale` или HPA по CPU. Сервисы stateless (состояние — в PostgreSQL, сессии — в JWT),
реплики делят одну очередь RabbitMQ, outbox защищён `SKIP LOCKED` (раздел 9). Узкие места —
один экземпляр PostgreSQL и RabbitMQ.

**Почему `imagePullPolicy: IfNotPresent` и тег `1.0`, а не `latest`?**
Образы собраны внутри Minikube и в registry их нет. Для тега `latest` Kubernetes по умолчанию всегда
пытается скачать образ (`Always`) и получил бы `ErrImagePull`. Конкретный тег к тому же делает развёртывание
воспроизводимым: видно, какая версия запущена.

**Почему PostgreSQL — StatefulSet, а сервисы — Deployment?**
Сервисы взаимозаменяемы: любой под может обработать любой запрос, имя и диск не важны. Базе нужны
стабильное имя и свой постоянный том, который «едет» за подом при пересоздании — это даёт StatefulSet.

## Структура `k8s/`

```
k8s/
├── kustomization.yaml          # точка входа: kubectl apply -k k8s
├── namespace.yaml              # namespace food-delivery
├── configmap.yaml              # food-config (все сервисы), gateway-config
├── secrets.env.example         # шаблон секретов → k8s/secrets.env (не в Git) → Secret food-secrets
├── infra/
│   ├── postgres.yaml           # ConfigMap postgres-init + Service + StatefulSet (PVC 1Gi)
│   └── rabbitmq.yaml           # Service + StatefulSet (PVC 1Gi)
├── services/
│   ├── auth-service/           # deployment.yaml + service.yaml
│   ├── restaurant-service/
│   ├── order-service/
│   ├── payment-service/
│   ├── delivery-service/
│   ├── notification-service/
│   └── review-service/
├── gateway/                    # deployment.yaml + service.yaml (NodePort 30080)
├── jobs/
│   └── demo-seed.yaml          # Job с демо-данными
└── optional/
    └── hpa-order-service.yaml  # автомасштабирование (применяется отдельно)
```
