from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", extra="ignore")

    gemini_api_key: str = ""
    gemini_text_model: str = "gemini-3.1-flash-lite"
    gemini_tts_model: str = "gemini-3.8-flash-lite-tts"
    gemini_tts_voice: str = "Kore"
    # Real-time voice model used by the robot (streams speech back in ~2 s). Empty = use the
    # slower understand -> text -> TTS pipeline above.
    gemini_live_model: str = "gemini-3.8-live"

    # Apify Instagram integration (optional; background-synced & cached in SQLite)
    apify_api_token: str = ""
    apify_instagram_actor: str = "apify~instagram-scraper"
    apify_default_instagram_handle: str = ""
    apify_default_family_name: str = ""
    apify_default_relationship: str = "family"
    apify_sync_interval_minutes: int = 360
    apify_results_limit: int = 5

    # Local Node bridge (whatsapp/bridge.mjs) that reads the family WhatsApp group
    whatsapp_bridge_url: str = "http://127.0.0.1:8787"

    database_url: str = "sqlite:///./eldercompanion.db"

    snooze_minutes: int = 10
    # A delivered reminder with no response after this long is logged as missed. Turn it down
    # to 1-2 minutes if you want to demo a missed dose without waiting.
    reminder_missed_after_minutes: int = 15

    jwt_secret: str = "change-me-to-a-random-string"
    jwt_expire_minutes: int = 43200
    jwt_algorithm: str = "HS256"

    demo_caregiver_email: str = "demo@eldercompanion.ai"
    demo_caregiver_password: str = "demo1234"
    demo_caregiver_name: str = "Demo Caregiver"
    demo_elder_name: str = "Grandma Rose"

    cors_origins: str = "http://localhost:3000"

    audio_upload_dir: Path = BASE_DIR / "audio_uploads"

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


settings = Settings()
settings.audio_upload_dir.mkdir(parents=True, exist_ok=True)
