import pytest
from pydantic import ValidationError

from src.config import Settings

REQUIRED = {
    "DATABASE_URL": "sqlite+aiosqlite://",
    "SECRET_KEY_ACCESS": "a" * 40,
    "SECRET_KEY_REFRESH": "b" * 40,
    "STRIPE_SECRET_KEY": "sk_test_dummy",
    "STRIPE_WEBHOOK_SECRET": "whsec_test",
}


def test_password_hashing_cost_is_production_grade_by_default():
    # The tests run with the minimum cost (see conftest), so the default is read from the field, not from the env.
    assert Settings.model_fields["BCRYPT_ROUNDS"].default == 14


def test_the_tests_themselves_use_the_cheapest_hashing():
    assert Settings(_env_file=None, **REQUIRED).BCRYPT_ROUNDS == 4


def test_the_bcrypt_rounds_must_be_a_valid_work_factor():
    for rounds in (3, 32):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **REQUIRED, BCRYPT_ROUNDS=rounds)
