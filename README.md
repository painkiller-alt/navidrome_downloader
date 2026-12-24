# navidrome_downloader

Telegram-бот: принимает MP3-трек, заливает его на FTP в папку `music`
под именем `Исполнитель - Название.mp3` и запускает рескан библиотеки Navidrome.

## Как работает

1. Пользователь присылает MP3 (аудио или документ, до 20 МБ).
2. Бот проверяет, что `user_id` есть в `ALLOWED_USER_IDS`.
3. Имя `Исполнитель - Название` берётся из ID3-тегов файла (`artist`/`albumartist` + `title`).
   Если тегов нет — используется валидная подпись к файлу, а если её нет,
   бот спрашивает название сообщением и ждёт ответ в формате `Исполнитель - Название`.
4. Файл скачивается во временную папку и заливается на FTP как
   `.<имя>.part`, затем переименовывается в `<имя>.mp3`.
5. Через ~65 секунд через Subsonic API вызывается `startScan`; бот ждёт завершения скана
   (`getScanStatus`) и проверяет, что трек появился в библиотеке (`search3`),
   после чего присылает уведомление «Трек загружен в Navidrome».

## Настройка

```bash
cp .env.example .env
# заполнить .env
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python main.py
```

Свой Telegram ID можно узнать командой `/id` в боте.

Тесты именования:

```bash
.venv/bin/python -m unittest discover -s tests -v
```

## Деплой на сервер (systemd)

```bash
# на сервере
sudo useradd --system --home /opt/navidrome_downloader --shell /usr/sbin/nologin navidrome-bot
sudo mkdir -p /opt/navidrome_downloader
# скопировать файлы проекта в /opt/navidrome_downloader
sudo python3 -m venv /opt/navidrome_downloader/.venv
sudo /opt/navidrome_downloader/.venv/bin/pip install -r /opt/navidrome_downloader/requirements.txt
sudo cp deploy/navidrome-downloader.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now navidrome-downloader
journalctl -u navidrome-downloader -f
```

Файл `.env` должен быть доступен пользователю `navidrome-bot` (например, `chown root:navidrome-bot .env && chmod 640 .env`).

## Если сервер не видит api.telegram.org

На некоторых серверах IP из DNS заблокирован, а другие IP Telegram доступны.
Поможет запись в `/etc/hosts`, например:

```
149.154.167.220 api.telegram.org
```

Если бот перестанет подключаться — проверьте `curl -4 -I https://api.telegram.org/`
и при необходимости замените IP.

## Ограничения

- Обычный Telegram Bot API отдаёт ботам файлы только до 20 МБ. FLAC и крупные MP3 не пройдут.
- Navidrome не поддерживает FTP как источник музыки напрямую: FTP-папка должна быть
  смонтирована на сервере Navidrome (или FTP и Navidrome стоят на одной машине).
