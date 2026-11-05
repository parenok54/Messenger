"""Общая настройка тестов.

По умолчанию приложение стартует в продакшен-режиме (DEBUG=False) и требует
надёжный SECRET_KEY. Тесты задают окружение явно, до импорта приложения.
"""
import os
import secrets
import sys
from pathlib import Path

os.environ.setdefault("DEBUG", "True")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
