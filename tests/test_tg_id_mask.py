"""Короткий токен вместо полного Telegram id: один и тот же id даёт один токен, хвост номера не входит."""
import re

from shared.tg_id_mask import mask_telegram_id, mask_telegram_id_in_text


def test_same_id_same_token_and_full_decimal_stays_out():
    raw = 424890101
    token = mask_telegram_id(raw)
    assert token == mask_telegram_id(str(raw)) == mask_telegram_id(-raw)
    assert token != mask_telegram_id(raw + 1)
    assert mask_telegram_id("nope") == mask_telegram_id(None) == "tg·?"
    assert re.fullmatch(r"tg·[0-9a-f]{8}", token)
    assert str(raw) not in token
    hidden = mask_telegram_id_in_text(f"fail {raw} end", raw)
    assert str(raw) not in hidden and token in hidden
    assert mask_telegram_id_in_text("id 12 and 123", 12) == f"id {mask_telegram_id(12)} and 123"
