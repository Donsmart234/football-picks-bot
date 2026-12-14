"""Mini App tests.

    python tests/test_webapp.py            # offline: initData validation unit tests (fake bot token)
    (the /api/cook endpoint is covered in tests/test_cook.py)

No Telegram token is needed: a fake token signs the initData.
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import os
import time
from pathlib import Path

os.environ.setdefault("FRA_WARMER", "0")   # no background warm-up during tests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from webapp import MiniApp, sign_init_data, validate_init_data  # noqa: E402

FAKE_TOKEN = "123456:TEST-fake-token-not-real"
OWNER = 8590854295
FAILS = 0


def check(cond: bool, msg: str) -> None:
    global FAILS
    print(("  PASS " if cond else "  FAIL ") + msg)
    FAILS += 0 if cond else 1


def fields(uid: int = OWNER, age: int = 10) -> dict:
    return {"auth_date": str(int(time.time()) - age), "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
            "user": json.dumps({"id": uid, "first_name": "Owner", "username": "owner", "language_code": "en"},
                               separators=(",", ":"))}


def unit() -> None:
    print("1) initData validation")
    good = sign_init_data(fields(), FAKE_TOKEN)
    check(validate_init_data(good, FAKE_TOKEN, OWNER) is not None, "valid owner initData accepted")
    check(validate_init_data(good, "999:other-token", OWNER) is None, "wrong bot token rejected")
    check(validate_init_data(sign_init_data(fields(uid=42), FAKE_TOKEN), FAKE_TOKEN, OWNER) is None,
          "other user rejected")
    check(validate_init_data(sign_init_data(fields(age=25 * 3600), FAKE_TOKEN), FAKE_TOKEN, OWNER) is None,
          "auth_date older than 24h rejected")
    check(validate_init_data(sign_init_data(fields(age=23 * 3600), FAKE_TOKEN), FAKE_TOKEN, OWNER) is not None,
          "auth_date 23h old accepted")
    tampered = good.replace("Owner", "Evil")
    check(validate_init_data(tampered, FAKE_TOKEN, OWNER) is None, "tampered payload rejected")
    no_hash = "&".join(p for p in good.split("&") if not p.startswith("hash="))
    check(validate_init_data(no_hash, FAKE_TOKEN, OWNER) is None, "missing hash rejected")
    check(validate_init_data("", FAKE_TOKEN, OWNER) is None, "empty rejected")
    check(validate_init_data(good, FAKE_TOKEN, None) is None, "no owner configured rejected")
    check(validate_init_data(good + "&auth_date=1", FAKE_TOKEN, OWNER) is None, "duplicate key rejected")
    # Known vector shape: Telegram signs every field except hash, sorted, joined by \n (incl. signature if present)
    with_sig = dict(fields(), signature="abc")
    check(validate_init_data(sign_init_data(with_sig, FAKE_TOKEN), FAKE_TOKEN, OWNER) is not None,
          "extra fields (signature) included in check string")


if __name__ == "__main__":
    unit()
    print("FAILURES:", FAILS)
    sys.exit(1 if FAILS else 0)
