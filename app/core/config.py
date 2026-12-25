from pathlib import Path
from pydantic import  EmailStr
from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    # App
    APP_NAME: str = "NexAuth"
    APP_ENV: str = "development"
    APP_DEBUG: bool = True
    APP_URL: str = "http://localhost:8000"

    # Database
    DB_CONNECTIVITY: str = "MSSQL"
    DB_DRIVER: str
    DB_SERVER: str
    DB_PORT: int = 1433
    DB_NAME: str
    DB_USER: str
    DB_PASSWORD: str
    
    REDIS_HOST: str
    REDIS_PASSWORD: str
    REDIS_DB  : int = 0
    REDIS_PORT: int = 6379

    # JWT
    SECRET_KEY: str
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 22

    # Tenant root-user email verification (OTP + signed token flow)
    # Single role slug (e.g. "root") assigned to every new tenant root user.
    # Must match an ACTIVE global role (tenant_service_id IS NULL) in `roles`.
    PROMINENT_TENANT_ROLE: str
    ROOT_VERIFICATION_OTP_EXPIRE_MINUTES: int = 10
    ROOT_VERIFICATION_MAX_ATTEMPTS: int = 5
    ROOT_VERIFICATION_TOKEN_EXPIRE_MINUTES: int = 30

    # Email
    MAIL_USERNAME: str
    MAIL_PASSWORD: str
    MAIL_FROM: EmailStr
    MAIL_FROM_NAME: str
    MAIL_PORT: int
    MAIL_SERVER: str
    MAIL_STARTTLS: bool = True
    MAIL_SSL_TLS: bool = False
    MAIL_TLS: bool 
    MAIL_SSL: bool 
    USE_CREDENTIALS: bool = True
    VALIDATE_CERTS: bool = True

    # CORS
    CORS_ORIGINS_PUBLIC: str = "*"  # comma-separated: domain1.com,domain2.com
    CORS_ORIGINS_PRIVATE: str = "http://localhost:3000"  # comma-separated

    # Chatbot
    DOCUMENTS_PATH: str = "documents"
    MAX_CHUNKS_PER_QUERY: int = 5
    SIMILARITY_THRESHOLD: float = 0.5
    FALLBACK_SIMILARITY_THRESHOLD: float = 0.2
    CHUNK_SIZE: int = 500
    CHUNK_OVERLAP: int = 50
    EMBEDDING_TOKENS_LIMIT: int = 8191
    MAX_CONTEXT_TOKENS: int = 8192
    CONTEXT_RESERVE_TOKENS: int = 1024
    CONTEXT_HISTORY_MESSAGES: int = 10

    # Chitchat classification
    CHITCHAT_MAX_LENGTH: int = 20          # Hard character cap above which retrieval is never skipped
    CHITCHAT_MAX_WORDS: int = 5           # Word count threshold for "short message"
    CHITCHAT_ENABLED: bool = True          # Kill switch to disable the classifier entirely

    @property
    def sync_min_file_size_bytes(self) -> int:
        return int(self.SYNC_MIN_FILE_SIZE_MB * 1024 * 1024)

    @property
    def sync_max_file_size_bytes(self) -> int:
        return int(self.SYNC_MAX_FILE_SIZE_MB * 1024 * 1024)

    # LLM providers
    PRIMARY_LLM: str = "openai"
    OPENAI_API_KEY: str = ""
    OPENAI_BASE_URL: str = "https://api.openai.com/v1"
    OPENAI_MODEL: str = "gpt-4o-mini"
    AZURE_OPENAI_API_KEY: str = ""
    AZURE_OPENAI_BASE_URL: str = ""
    AZURE_OPENAI_MODEL: str = ""
    AZURE_OPENAI_API_VERSION: str = "2024-06-01"
    ANTHROPIC_API_KEY: str = ""
    DEEPSEEK_API_KEY: str = ""
    DEEPSEEK_BASE_URL: str = "https://api.deepseek.com/v1"

    # ── OCR pipeline ─────────────────────────────────────────────────────────
    # Engine selection: "auto" (paddle -> rapidocr -> tesseract), or force one
    # of paddle, rapidocr, tesseract, or remote.
    OCR_ENGINE: str = "auto"
    OCR_LANG: str = "en"                 # English-only for now (see ocr_module.md)
    OCR_REMOTE_URL: str = ""              # Public base URL of the remote OCR service
    OCR_REMOTE_TOKEN: str = ""            # Shared bearer token for the remote OCR service
    OCR_REMOTE_TIMEOUT_SECONDS: int = 180  # Includes upload and inference time
    OCR_REMOTE_MAX_RETRIES: int = 1         # retries for 429/5xx/timeouts
    OCR_REMOTE_FIELD_CONFIDENCE: float = 0.80  # default per-field confidence for remote
    OCR_REMOTE_MAX_EDGE: int = 2400         # resize before upload (px, long edge)
    OCR_REMOTE_IMAGE_FORMAT: str = "jpeg"   # jpeg | png
    OCR_REMOTE_JPEG_QUALITY: int = 90
    OCR_REMOTE_MAX_IMAGE_MB: float = 5.0    # per uploaded page
    # Image preprocessing (see services/preprocess.py)
    OCR_PREPROCESS_MAX_PIXELS: int = 50_000_000
    OCR_PREPROCESS_MIN_SIDE: int = 80
    OCR_PREPROCESS_AUTO_ORIENT: bool = True
    OCR_PREPROCESS_DESKEW: bool = True
    OCR_PREPROCESS_UPSCALE_BELOW: int = 1000
    OCR_PREPROCESS_BLUR_THRESHOLD: float = 45.0
    OCR_PREPROCESS_MIN_BRIGHTNESS: float = 25.0
    OCR_PREPROCESS_MAX_GLARE: float = 0.12
    OCR_PREPROCESS_MAX_SHADOW_DELTA: float = 70.0
    OCR_DPI: int = 300                   # rasterization DPI for scanned PDF pages
    OCR_MAX_PAGES: int = 10              # per document; extra pages are dropped
    OCR_MAX_FILES: int = 20              # per batch request
    OCR_MAX_FILE_MB: int = 25            # per file
    OCR_SYNC_MAX_FILES: int = 5          # above this, sync mode degrades to async
    # Storage root for uploaded originals. Empty -> DOCUMENTS_PATH/ocr
    OCR_STORAGE_PATH: str = ""
    # Extraction behaviour
    OCR_NORMALIZE_DEVANAGARI: bool = False  # ०-९ -> 0-9 (enable when ne OCR lands)
    OCR_CONFIDENCE_THRESHOLD: float = 0.70  # below this a field needs review
    OCR_AUTO_ACCEPT: bool = False           # False = everything starts needs_review
    OCR_EXPORT_FIXTURES: bool = False       # append human corrections to fixtures
    # Local LLM (ollama on the docker host) — structuring only, never arithmetic
    OCR_LLM_ENABLED: bool = False
    OCR_LLM_MIN_CONFIDENCE: float = 0.60    # only fields below this go to the LLM
    OLLAMA_BASE_URL: str = "http://host.docker.internal:11434"
    OLLAMA_MODEL: str = "qwen2.5:3b"
    OLLAMA_TIMEOUT_SECONDS: int = 60

    # Embeddings
    EMBEDDING_PROVIDER: str = "openai"
    EMBEDDING_BASE_URL: str = "https://api.openai.com/v1"
    EMBEDDING_API_KEY: str = ""
    EMBEDDING_API_VERSION: str = "2024-06-01"
    EMBEDDING_MODEL: str = "text-embedding-3-small"
    EMBEDDING_DIMENSIONS: int = 1536
    EMBEDDING_BATCH_SIZE: int = 64

    # Azure SharePoint
    AZURE_CLIENT_ID: str = ""
    AZURE_CLIENT_SECRET: str = ""
    AZURE_TENANT_ID: str = ""

    class Config:
        env_file = str(Path(__file__).resolve().parent.parent.parent / ".env")
    
    @property
    def cors_public_origins(self) -> list:
        """Parse comma-separated public origins"""
        if self.CORS_ORIGINS_PUBLIC == "*":
            return ["*"]
        return [origin.strip() for origin in self.CORS_ORIGINS_PUBLIC.split(",")]
    
    @property
    def cors_private_origins(self) -> list:
        """Parse comma-separated private origins"""
        return [origin.strip() for origin in self.CORS_ORIGINS_PRIVATE.split(",")]

settings = Settings()