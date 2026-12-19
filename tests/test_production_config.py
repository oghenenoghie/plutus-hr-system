from pytest import raises

from app.core.config import Settings


def test_local_settings_keep_development_defaults() -> None:
    settings = Settings(environment="local")
    settings.assert_production_safe()


def test_production_rejects_default_jwt_secret() -> None:
    settings = Settings(environment="production", require_rls_enforced=True)
    with raises(RuntimeError, match="JWT_SECRET"):
        settings.assert_production_safe()


def test_production_rejects_default_storage_signing_secret() -> None:
    settings = Settings(
        environment="production",
        jwt_secret="a-unique-production-jwt-secret-with-more-than-32-chars",
        require_rls_enforced=True,
    )
    with raises(RuntimeError, match="OBJECT_STORAGE_SIGNING_SECRET"):
        settings.assert_production_safe()


def test_production_requires_rls_enforcement() -> None:
    settings = Settings(
        environment="production",
        jwt_secret="a-unique-production-jwt-secret-with-more-than-32-chars",
        object_storage_signing_secret=(
            "a-unique-production-storage-signing-secret-with-more-than-32-chars"
        ),
    )
    with raises(RuntimeError, match="REQUIRE_RLS_ENFORCED"):
        settings.assert_production_safe()


def test_production_accepts_unique_secrets_and_rls_enforcement() -> None:
    settings = Settings(
        environment="production",
        jwt_secret="a-unique-production-jwt-secret-with-more-than-32-chars",
        object_storage_signing_secret=(
            "a-unique-production-storage-signing-secret-with-more-than-32-chars"
        ),
        require_rls_enforced=True,
    )
    settings.assert_production_safe()
