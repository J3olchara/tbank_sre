# Домашняя работа 08 — стратегии развёртывания

Taskboard развёртывается в отдельном профиле minikube `tbank-sre-gateway`. Нужны работающий Docker с поддержкой `docker build`, minikube, kubectl, Helm и Python 3.9 или новее. Контроллер Envoy Gateway устанавливается официальным Helm-чартом версии `v1.10.0` по схеме из [официального Quickstart](https://gateway.envoyproxy.io/v1.10/tasks/quickstart/).

```bash
make gateway-start gateway-build gateway-install gateway-deploy gateway-validate
make gateway-forward
```

`gateway-build` собирает два образа одного приложения с маркировкой `v1` и `v2` и загружает их в minikube. `gateway-deploy` запускает PostgreSQL с PVC, применяет миграции и поднимает две реплики каждой версии. Пароль стенда создаётся в игнорируемом `homework/08/.env`. Envoy слушает на порту 80 внутри кластера. Port-forward открывает его на `127.0.0.1:18090`.

В другом терминале запустите демонстрацию. Она последовательно применит маршруты, проверит ответы и запишет CSV и логи подов в `artifacts/hw08`.

```bash
make gateway-check-hw08
```

| Стратегия | Манифест или действие |
| --- | --- |
| Rolling | [Deployment и Service](../../deploy/k8s/gateway/rolling/kustomization.yaml), [маршрут](../../deploy/k8s/gateway/routes/rolling.yaml), затем `kubectl set image` |
| Blue/Green | [100/0](../../deploy/k8s/gateway/routes/v1.yaml) → [0/100](../../deploy/k8s/gateway/routes/v2.yaml) → [100/0](../../deploy/k8s/gateway/routes/v1.yaml) |
| Canary | [90/10](../../deploy/k8s/gateway/routes/canary-90-10.yaml) → [50/50](../../deploy/k8s/gateway/routes/canary-50-50.yaml) → [0/100](../../deploy/k8s/gateway/routes/v2.yaml) |
| A/B | [HTTPRoute](../../deploy/k8s/gateway/routes/ab.yaml) с точным совпадением `X-Experiment: beta` |
| Shadow | [HTTPRoute](../../deploy/k8s/gateway/routes/shadow.yaml) с `RequestMirror` для `GET /api/tasks` и `GET /api/tasks/{id}` |

Каждый манифест маршрута обновляет один `HTTPRoute taskboard`. Скрипт проверяет `Accepted` и `ResolvedRefs` для текущего поколения маршрута перед сериями запросов. В конце активен маршрут `100/0`.

Для записи живого вывода нужны Playwright, Chromium и FFmpeg. Запись сама запускает проверку и пишет `artifacts/homework-08-demo.mp4` и `artifacts/hw08/session.log`. Если Chromium уже установлен, его путь можно передать в `CHROME_BIN`.

```bash
python3 -m pip install playwright
python3 -m playwright install chromium
make gateway-record-hw08
```

[Отчёт и результаты](Отчёт.md)
