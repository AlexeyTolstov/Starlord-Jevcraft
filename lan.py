"""Check the already-open Minecraft Java LAN game before starting Starlord."""
from io import BytesIO
import json
import os
import socket

HOST = "127.0.0.1"
PORT = 25565
VERSION = "26.1"
PROTOCOL = 775


def varint(number):
    if not 0 <= number <= 0x7fffffff:
        raise ValueError("Invalid packet size")
    result = bytearray()
    while number >= 128:
        result.append((number & 127) | 128)
        number >>= 7
    result.append(number)
    return bytes(result)


def read_number(stream):
    n = 0
    for shift in range(0, 35, 7):
        byte = stream.read(1)
        if not byte:
            raise ValueError("Incomplete status response")
        n |= (byte[0] & 127) << shift
        if byte[0] < 128:
            return n
    raise ValueError("Invalid status number")


def read_status(stream):
    length = read_number(stream)
    if not 2 <= length <= 1024 * 1024:
        raise ValueError("Invalid status length")
    body = stream.read(length)
    packet = BytesIO(body)
    if len(body) != length or read_number(packet) != 0:
        raise ValueError("Invalid status packet")
    size = read_number(packet)
    raw = packet.read()
    if len(raw) != size:
        raise ValueError("Invalid JSON length")
    result = json.loads(raw.decode("utf-8"))
    version = result.get("version") if isinstance(result, dict) else None
    if not isinstance(version, dict) or type(version.get("protocol")) is not int:
        raise ValueError("Invalid Minecraft version")
    if version["protocol"] != PROTOCOL or version.get("name") == "1.20":
        raise RuntimeError(f"Мир несовместим. В TLauncher выбери Minecraft Java {VERSION} и заново открой мир для сети.")


def check():
    address = HOST.encode("ascii")
    # Handshake for server status, followed by the empty status request.
    hello = (b"\x00" + varint(PROTOCOL) + varint(len(address)) + address
             + PORT.to_bytes(2, "big") + b"\x01")
    try:
        with socket.create_connection((HOST, PORT), timeout=4) as connection:
            connection.sendall(varint(len(hello)) + hello + b"\x01\x00")
            with connection.makefile("rb") as stream:
                read_status(stream)
    except OSError as exc:
        raise RuntimeError(f"Мир не отвечает на {HOST}:{PORT}. Проверь порт в чате Minecraft.") from exc
    except (ValueError, RecursionError) as exc:
        raise RuntimeError(f"На порту {PORT} нет корректного ответа Minecraft Java.") from exc


def wait_for_world(*, interactive):
    username = os.environ.get("BOT_NAME") or "Starlord"
    if interactive:
        print(f"""
Открой TLauncher и запусти Minecraft Java {VERSION}.
Выбери одиночную игру и открой тестовый мир выживания.
Нажми Esc → Открыть для сети. В поле порта укажи {PORT}.
Нажми «Начать игру по сети». Проверь номер порта в чате.
Оставь игру открытой. Бот войдёт под именем {username}.""", flush=True)
    while True:
        if interactive:
            input("Когда мир открыт, нажми Enter в этом окне. Отмена — Ctrl+C. ")
        try:
            check()
        except RuntimeError as err:
            if not interactive:
                raise
            print(f"{err} Если порт другой, выйди в меню, вернись в мир и открой его на {PORT}.", flush=True)
        else:
            print(f"Minecraft Java отвечает на {HOST}:{PORT}. Подключаю {username}…", flush=True)
            return
