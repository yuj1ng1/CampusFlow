"""读取 CampusFlow 的运行配置并隐藏敏感配置的具体值。"""

from typing import Literal

from fastapi import Request
from pydantic import AnyHttpUrl, PositiveInt, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


class Settings(BaseSettings):
    """加载环境变量与项目根目录的本地 .env，校验服务启动所需配置。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    mysql_dsn: SecretStr
    qdrant_url: AnyHttpUrl = AnyHttpUrl("http://qdrant:6333")
    mcp_server_url: AnyHttpUrl = AnyHttpUrl("http://mcp_server:8001/mcp")
    jwt_secret_key: SecretStr
    jwt_access_token_minutes: PositiveInt = 60
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]

    llm_provider: Literal["cloud", "ollama"] = "cloud"
    llm_base_url: AnyHttpUrl = AnyHttpUrl("https://api.deepseek.com/v1")
    llm_api_key: SecretStr | None = None
    llm_model: str = "deepseek-chat"
    embedding_base_url: AnyHttpUrl = AnyHttpUrl("https://api.siliconflow.cn/v1")
    embedding_api_key: SecretStr | None = None
    embedding_model: str = "BAAI/bge-m3"
    rerank_model: str = "BAAI/bge-reranker-v2-m3"

    @field_validator("mysql_dsn")
    @classmethod
    def validate_mysql_dsn(cls, value: SecretStr) -> SecretStr:
        """校验驱动与目标库，避免因配置缺失意外连接默认库。"""
        try:
            url = make_url(value.get_secret_value())
        except (ArgumentError, ValueError):
            raise ValueError("MYSQL_DSN 无法解析") from None
        if url.drivername != "mysql+asyncmy" or not url.host or not url.database:
            raise ValueError("MYSQL_DSN 必须指定 mysql+asyncmy 驱动、主机和数据库")
        return value

    @field_validator("jwt_secret_key")
    @classmethod
    def validate_jwt_key(cls, value: SecretStr) -> SecretStr:
        """拒绝模板值和长度不足的 JWT 签名密钥。"""
        key = value.get_secret_value()
        if key == "replace_with_random_32_byte_secret" or len(key.strip().encode("utf-8")) < 32:
            raise ValueError("JWT_SECRET_KEY 必须替换为至少 32 字节的随机密钥")
        return value


def get_app_settings(request: Request) -> Settings:
    """获取当前应用实例的配置，供路由和鉴权依赖共用。"""
    return request.app.state.settings
