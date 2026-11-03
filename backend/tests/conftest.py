"""Общая настройка тестов.

По умолчанию приложение стартует в продакшен-режиме (DEBUG=False) и требует
надёжный SECRET_KEY. Тесты задают окружение явно, до импорта приложения.
"""
import os
import sys
from pathlib import Path

os.environ.setdefault("DEBUG", "True")
os.environ.setdefault("SECRET_KEY", "test-secret-key-for-unit-tests-only-0123456789")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
