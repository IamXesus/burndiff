# Обновление burndiff до v0.3.0 на VM127

Runbook для согласованного окна Production. Целевая VM — `192.168.3.127`,
UI — `192.168.3.127:18788`, база на хосте — `/opt/burndiff/data/burndiff.db`.
Источник транскриптов — `192.168.1.228`. Сохраните доступ к UI и ingest в
приватной LAN. Токен защищает запись через ingest, а доступ к чтению UI и API
ограничивается сетью.

## 1. Подготовить образ и откат

1. Сверьте одобренный релизный коммит и четыре зелёные джобы CI. На VM127
   сверьте запущенные сервисы, образ каждого контейнера, публикацию портов,
   upstream и подключение базы. Оба контейнера должны видеть ту же базу
   (обычно `/opt/burndiff/data:/data`, путь в контейнере `/data/burndiff.db`).
   Сверьте владельца и права каталога и файла. Нужно место для нового образа,
   снимка БД, восстановленной копии, временной БД reindex и роста WAL.
2. Сохраните текущие Compose-файлы, параметры проекта и ссылки на файлы
   окружения в защищённом каталоге. Закрепите каждый текущий image ID отдельным
   локальным тегом для отката (`docker image tag IMAGE_ID ROLLBACK_TAG`).
   Проверьте, что сохранённая конфигурация отката ссылается на эти теги.
3. Соберите образ из отдельного checkout утверждённого коммита, используя его
   путь в `release_checkout`. Собрать и проверить версию можно до окна записи.

   ```sh
   release_image="burndiff:0.3.0-$(git -C "$release_checkout" rev-parse --short HEAD)"
   docker build -t "$release_image" "$release_checkout"
   docker run --rm --network none "$release_image" --version
   ```

4. Подготовьте релизную конфигурацию из действующей конфигурации VM127.
   Сохраните имя проекта, порты, upstream, монтирования и путь к БД. Для
   `ui` и `proxy` укажите новый локальный образ и `pull_policy: never`.
   Если нужен ingest, передайте `BURNDIFF_INGEST_TOKEN` только в `ui` из
   защищённого окружения. Используйте один секрет на приёмнике и на .228.
   Значение храните вне репозитория и вывода команд, например в файле
   окружения с правами `0600`. Для своего каталога смонтируйте его только
   для чтения в оба контейнера и передайте путь внутри них через
   `BURNDIFF_PRICING_PATH`. Проверьте обе конфигурации командой
   `docker compose config --quiet`.

Далее команды `docker compose` выполняйте с теми же параметрами проекта
(`-p`, `-f`, `--env-file`, если они используются). На каждом шаге выбирайте
явно указанную версию конфигурации. Имена сервисов в примерах — `ui` и `proxy`.

## 2. Дренировать запись и сделать согласованный снимок

Остановите watcher на .228, сохранив его файл состояния. Приостановите другие
писатели и подачу новых запросов к прокси. Дождитесь окончания запросов,
включая стримы и запись захвата после ответа. В текущей конфигурации
остановите сервисы командой `docker compose stop -t 60 ui proxy`. Убедитесь,
что сторонние процессы закрыли базу. Держите запись приостановленной до
проверки новой версии. Так снимок останется точкой отката без потери
подтверждённых записей.

На VM127 используйте `python3` со стандартным `sqlite3`. SQLite Online Backup
API включает зафиксированные страницы из WAL. Обычное копирование файла
`burndiff.db` при активном WAL может пропустить их. Сохраните следующий блок
как `sqlite-snapshot.py` в защищённом рабочем каталоге оператора. Он также
используется при восстановлении.

```python
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

source, target = map(Path, sys.argv[1:])
uri = source.resolve(strict=True).as_uri() + "?mode=ro"
with closing(sqlite3.connect(uri, uri=True)) as reader:
    target.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(target)) as snapshot:
        reader.backup(snapshot)
        mode = snapshot.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
        if mode != "delete":
            raise SystemExit(f"Unexpected snapshot journal mode: {mode}")
        if snapshot.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise SystemExit("Snapshot integrity check failed")
        if snapshot.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise SystemExit("Snapshot foreign key check failed")
        for table in ("turns", "blobs"):
            count = snapshot.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            print(f"{table}={count}")
```

```sh
set -eu
umask 077
db=/opt/burndiff/data/burndiff.db
backup_dir=$(mktemp -d /opt/burndiff/backup-v0.3.0.XXXXXX)
backup="$backup_dir/burndiff.db"
python3 ./sqlite-snapshot.py "$db" "$backup"
sha256sum "$backup" > "$backup.sha256"
```

Запишите путь снимка и контрольные числа. При ошибке снимка оставьте
релизные изменения отложенными и выясните причину.

## 3. Выполнить reindex и запустить новую версию

Пока писатели остановлены, используйте релизную конфигурацию для одноразового
контейнера. Он получит тот же путь к БД и тот же каталог тарифов, что и UI.

```sh
docker compose run --rm --no-deps ui reindex --db /data/burndiff.db --dry-run
```

Проверьте сводку `scanned`, `would change` и `without archived requests`.
Ходы без архивированных запросов сохраняют классификацию. Если сводка
соответствует архиву, примените изменения и повторите пробный запуск.

```sh
docker compose run --rm --no-deps ui reindex --db /data/burndiff.db
docker compose run --rm --no-deps ui reindex --db /data/burndiff.db --dry-run
```

Ожидается `0 would change` после применения. Reindex сохраняет ходы и блобы,
но может удалить пустые прогоны и сессии. При ошибке, повторных изменениях или
несовпадении ожидаемых чисел удерживайте паузу записи и проверьте состояние БД.

```sh
docker compose up -d --no-build --pull never ui proxy
docker compose ps ui proxy
docker compose exec -T ui burndiff --version
```

С .228 проверьте UI и JSON из `/api/runs` и `/api/overview` по адресу
`http://192.168.3.127:18788`. Откройте сохранённый прогон и его трассу,
проверьте Compare, состояние прокси и его подключение к прежнему upstream.
Для этого шага достаточно чтения и проверок состояния без модельного вызова.
Если включили ingest, `POST /api/ingest` без авторизации должен вернуть
`401`. При выключенном ingest ожидается `404`.

## 4. Возобновить запись

После проверки верните трафик прокси. Если нужен удалённый ingest, установите
на .228 wheel v0.3.0 и используйте тот же токен из защищённого окружения.
Выберите нужные каталоги транскриптов и существующий файл состояния watcher.
Сохранение файла состояния и URL позволяет продолжить с подтверждённых
позиций. Первый запуск для нового назначения читает выбранные файлы заново.

```sh
burndiff watch --target http://192.168.3.127:18788 \
  --state "$BURNDIFF_WATCH_STATE" --path "$BURNDIFF_WATCH_PATH" --once
```

Убедитесь, что ожидаемые ходы видны в UI и повтор этого сканирования
не создаёт дублей. Затем запустите ту же команду без `--once` в существующем
менеджере процессов от пользователя с доступом к транскриптам. Используйте
один процесс на файл состояния. Запишите в релизный отчёт SHA, образ, путь
снимка, результат reindex и результат проверок.

## Откат до возобновления записи

Остановите новую версию с её Compose-конфигурацией. Снова убедитесь, что
`ui`, `proxy` и остальные процессы закрыли БД. Если трафик или watcher уже
возобновились, сначала остановите запись и отдельно сохраните согласованный
снимок текущей базы. Восстановление старого снимка и откат курсора watcher
после этого требуют сверки записей с Production-владельцем.

Проверьте хеш, разверните снимок рядом с рабочей БД и сравните выведенные
числа со снимком из шага 2. Этот же блок до перемещения файлов пригоден
для репетиции восстановления с путями в отдельном временном каталоге.

```sh
set -eu
umask 077
sha256sum -c "$backup.sha256"
restore_dir=$(mktemp -d "$(dirname "$db")/rollback-v0.3.0.XXXXXX")
restored="$restore_dir/restored.db"
python3 ./sqlite-snapshot.py "$backup" "$restored"
chown --reference="$db" "$restored"
chmod --reference="$db" "$restored"
```

После сверки переместите комплект прежних файлов в карантин на той же
файловой системе, затем установите проверенный файл по исходному пути.
Комплект нужен для разбора сбоя. Остатки прежнего WAL и SHM должны быть
убраны с рабочего пути до запуска сервиса.

```sh
set -eu
test -s "$restored"
mkdir "$restore_dir/quarantine"
for suffix in -wal -shm -journal ''; do
  if test -e "$db$suffix"; then
    mv -- "$db$suffix" "$restore_dir/quarantine/"
  fi
done
mv -- "$restored" "$db"
```

Запустите прежнюю конфигурацию с закреплёнными образами через
`docker compose up -d --no-build --pull never ui proxy`. Сверьте версию,
откройте сохранённый прогон и проверьте прокси до возобновления запросов.
Если раньше работал watcher, верните его прежние параметры и курсор,
соответствующие восстановленной базе.

[SQLite Online Backup API в Python 3.12](https://docs.python.org/3.12/library/sqlite3.html#sqlite3.Connection.backup)
