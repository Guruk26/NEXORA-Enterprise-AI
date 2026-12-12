from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Tell Pydantic to load values from a '.env' file and ignore extra/unknown variables in it
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    # Duplicate line — does the exact same thing as above and can be safely removed
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # AWS settings for cloud services, storage, and AI models
    aws_region: str = "us-east-1"  # Default AWS region if not set in the environment
    aws_access_key_id: str = ""  # AWS access key (empty by default; set via env or .env)
    aws_secret_access_key: str = ""  # AWS secret key (empty by default; set via env or .env)
    s3_bucket: str = ""  # Name of the AWS S3 bucket for storing files

    # Database connection string (e.g., Render PostgreSQL External Database URL)
    database_url: str = ""

    # Amazon Bedrock AI model IDs
    bedrock_embed_model: str = "amazon.titan-embed-text-v2:0"  # Model used to turn text into vectors (embeddings)
    bedrock_chat_model: str = "amazon.nova-lite-v1:0"  # Model used for text generation / chat responses

    # File and vector limits
    embed_dim: int = 1024  # Size (number of dimensions) of each embedding vector
    max_upload_bytes: int = 10485760  # Max allowed upload size in bytes (10 MB = 10 * 1024 * 1024)

    # Pinecone vector database settings (for storing and searching embeddings)
    pinecone_api_key: str = ""  # API key to authenticate with Pinecone
    pinecone_index_name: str = "nexora-enterprise-ai-index"  # Name of the Pinecone index to use
    pinecone_cloud: str = "aws"  # Cloud provider hosting the Pinecone index
    pinecone_region: str = "us-east-1"  # Cloud region where the Pinecone index lives
    pinecone_ready_timeout: int = 180  # Max seconds to wait for Pinecone to become ready

    # App behavior and memory settings
    min_relevance: float = 0.25  # Minimum similarity score (0.0 to 1.0) required to keep a search result
    hitl_enabled: bool = True  # Whether Human-in-the-Loop (manual review/approval) is turned on
    memory_turns: int = 6  # How many past conversation turns to keep in memory


@lru_cache  # Cache the result so Settings() is only created once and reused everywhere
def settings() -> Settings:
    # Read environment variables / .env file and return a Settings object
    return Settings()